"""Güvenlik kurallarının testleri: python -m unittest -v"""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

import bot
from bot import ConfigError, TZ


def at(y, m, d, hh=10, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=TZ)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.contacts = self.tmp / "contacts.csv"
        self.state = self.tmp / "sent.json"
        self.db = self.tmp / "birthdays.db"
        for name, value in (("CONTACTS_FILE", self.contacts), ("STATE_FILE", self.state), ("DB_FILE", self.db)):
            p = mock.patch.object(bot, name, value)
            p.start()
            self.addCleanup(p.stop)

    def write(self, text):
        self.contacts.write_text(text, encoding="utf-8")

    def load(self, text):
        """CSV'yi yaz ve veritabanına aktar (kullanıcının --import-csv adımı)."""
        self.write(text)
        return bot.import_csv()


class ContactParsing(Base):
    def test_valid_with_custom_message(self):
        self.write('name,phone,birthday,message\nAli,905551112233,15-03,"Canım {name}, iyi ki varsın!"\n')
        (c,) = bot.parse_contacts_csv()
        self.assertEqual(bot.build_message(c), "Canım Ali, iyi ki varsın!")

    def test_semicolon_excel_format(self):
        self.write("name;phone;birthday;message\nAli;905551112233;15-03;Selam {name}\n")
        self.assertEqual(bot.parse_contacts_csv()[0].message, "Selam {name}")

    def test_bad_inputs_rejected(self):
        bad = [
            "name,phone,birthday\nAli,5551112233,15-03\n",             # ülke kodu yok
            "name,phone,birthday\nAli,905551112233,31-02\n",           # geçersiz tarih
            "name,phone,birthday\nAli,905551112233,15\n",              # eksik ay
            "name,phone,birthday\nAli,905551112233,15-03\nVeli,905551112233,16-03\n",  # tekrar
            "name,phone,birthday,message\nAli,905551112233,15-03,Selam {isim}\n",      # bozuk yer tutucu
            "name,phone\nAli,905551112233\n",                           # eksik sütun
        ]
        for text in bad:
            self.write(text)
            with self.assertRaises(ConfigError, msg=text):
                bot.parse_contacts_csv()


class SafetyGate(Base):
    def test_whole_day_window_only_on_birthday(self):
        c = bot.Contact("Ali", "905551112233", 15, 3)
        cases = [
            (at(2026, 3, 14, 23, 59), False), (at(2026, 3, 16, 0, 0), False),   # komşu günler
            (at(2026, 3, 15, 0, 0), True), (at(2026, 3, 15, 8, 59), True),      # gün boyu açık
            (at(2026, 3, 15, 12, 0), True), (at(2026, 3, 15, 23, 59), True),
        ]
        for now, expected in cases:
            self.assertEqual(bot.check_sendable(c, now, {}) is None, expected, now)

    def test_narrowed_window_is_respected_and_not_postponed(self):
        c = bot.Contact("Ali", "905551112233", 15, 3)
        with mock.patch.object(bot, "SEND_FROM", (9, 0)), mock.patch.object(bot, "SEND_UNTIL", (21, 0)):
            self.assertIsNotNone(bot.check_sendable(c, at(2026, 3, 15, 8, 59), {}))
            self.assertIsNone(bot.check_sendable(c, at(2026, 3, 15, 9, 0), {}))
            self.assertIsNotNone(bot.check_sendable(c, at(2026, 3, 15, 21, 0), {}))
            self.assertIsNotNone(bot.check_sendable(c, at(2026, 3, 16, 10, 0), {}))  # ertesi güne ertelenmez

    def test_leap_day(self):
        c = bot.Contact("Ali", "905551112233", 29, 2)
        self.assertIsNone(bot.check_sendable(c, at(2027, 2, 28), {}))      # artık yıl değil
        self.assertIsNotNone(bot.check_sendable(c, at(2028, 2, 28), {}))   # artık yıl
        self.assertIsNone(bot.check_sendable(c, at(2028, 2, 29), {}))


class Delivery(Base):
    def run_at(self, now, send=None):
        sent = []
        send = send or (lambda p, t: sent.append((p, t)))
        phones = bot.deliver_due(send, now_fn=lambda: now, sleep_fn=lambda s: None)
        return phones, sent

    def test_sends_only_to_todays_birthdays_once(self):
        self.load("name,phone,birthday\nAli,905551112233,15-03\nVeli,905554445566,16-03\n")
        phones, _ = self.run_at(at(2026, 3, 15))
        self.assertEqual(phones, ["905551112233"])
        phones, _ = self.run_at(at(2026, 3, 15, 12))   # aynı gün tekrar: gitmemeli
        self.assertEqual(phones, [])

    def test_nothing_sent_when_csv_invalid(self):
        with self.assertRaises(ConfigError):
            self.load("name,phone,birthday\nAli,905551112233,15-03\nVeli,123,16-03\n")
        phones, _ = self.run_at(at(2026, 3, 15))
        self.assertEqual(phones, [])

    def test_failed_send_retries_limited(self):
        self.load("name,phone,birthday\nAli,905551112233,15-03\n")

        def boom(p, t):
            raise RuntimeError("ağ hatası")

        now = at(2026, 3, 15, 10)
        for i in range(6):  # 6 tur, 11 dk arayla
            self.run_at(now + timedelta(minutes=11 * i), send=boom)
        entry = bot.load_state()["2026"]["905551112233"]
        self.assertEqual(entry["attempts"], bot.MAX_ATTEMPTS)
        self.assertIsNone(entry["sent_at"])

    def test_retry_waits(self):
        self.load("name,phone,birthday\nAli,905551112233,15-03\n")
        calls = []

        def boom(p, t):
            calls.append(1)
            raise RuntimeError

        self.run_at(at(2026, 3, 15, 10, 0), send=boom)
        self.run_at(at(2026, 3, 15, 10, 1), send=boom)   # 10 dk dolmadı
        self.assertEqual(len(calls), 1)

    def test_midnight_crossing_blocks_second_message(self):
        self.load("name,phone,birthday\nAli,905551112233,15-03\nVeli,905554445566,15-03\n")
        # çağrı sırası: Ali ön kontrol, Ali son kontrol, Veli ön kontrol (hepsi 20:59), Veli son kontrol (bekleme sonrası: gece yarısı)
        times = iter([at(2026, 3, 15, 20, 59)] * 3 + [at(2026, 3, 16, 0, 5)] * 20)
        sent = []
        bot.deliver_due(lambda p, t: sent.append(p), now_fn=lambda: next(times), sleep_fn=lambda s: None)
        self.assertEqual(sent, ["905551112233"])   # Veli'ye ertesi gün gitmedi

    def test_daily_cap(self):
        rows = "".join(f"K{i},9055511122{i:02d},15-03\n" for i in range(10))
        self.load("name,phone,birthday\n" + rows)
        phones, _ = self.run_at(at(2026, 3, 15))
        self.assertEqual(len(phones), bot.MAX_PER_DAY)

    def test_old_state_format_is_respected(self):
        self.load("name,phone,birthday\nAli,905551112233,15-03\n")
        self.state.write_text('{"2026": ["905551112233"]}', encoding="utf-8")
        self.assertEqual(bot.migrate_json(), 1)
        phones, _ = self.run_at(at(2026, 3, 15))
        self.assertEqual(phones, [])

    def test_next_year_sends_again(self):
        self.load("name,phone,birthday\nAli,905551112233,15-03\n")
        self.run_at(at(2026, 3, 15))
        phones, _ = self.run_at(at(2027, 3, 15))
        self.assertEqual(phones, ["905551112233"])


class Database(Base):
    def test_bad_import_keeps_previous_list(self):
        self.load("name,phone,birthday\nAli,905551112233,15-03\n")
        with self.assertRaises(ConfigError):
            self.load("name,phone,birthday\nVeli,905554445566,16-03\nBozuk,123,17-03\n")
        self.assertEqual([c.name for c in bot.load_contacts()], ["Ali"])

    def test_removed_contact_gets_no_message(self):
        self.load("name,phone,birthday\nAli,905551112233,15-03\nVeli,905554445566,16-03\n")
        self.load("name,phone,birthday\nVeli,905554445566,16-03\n")   # Ali listeden çıkarıldı
        self.assertEqual(bot.deliver_due(lambda p, t: None, now_fn=lambda: at(2026, 3, 15)), [])

    def test_reimport_updates_existing_contact(self):
        self.load("name,phone,birthday\nAli,905551112233,15-03\n")
        self.load("name,phone,birthday\nAli Can,905551112233,20-04\n")
        (c,) = bot.load_contacts()
        self.assertEqual((c.name, c.day, c.month), ("Ali Can", 20, 4))

    def test_db_blocks_second_row_for_same_person_and_year(self):
        bot.record_attempt("905551112233", at(2026, 3, 15))
        with closing(bot.connect()) as db, self.assertRaises(sqlite3.IntegrityError):
            db.execute("INSERT INTO deliveries (phone, year) VALUES ('905551112233', 2026)")

    def test_db_rejects_invalid_contact(self):
        with closing(bot.connect()) as db:
            for phone, day in (("05551112233", 1), ("90555abc2233", 1), ("905551112233", 32)):
                with self.assertRaises(sqlite3.IntegrityError, msg=phone):
                    db.execute("INSERT INTO contacts (name, phone, day, month) VALUES ('X', ?, ?, 1)", (phone, day))

    def test_sent_record_is_never_overwritten(self):
        first = at(2026, 3, 15, 10)
        bot.record_attempt("905551112233", first)
        bot.mark_sent("905551112233", first)
        bot.mark_sent("905551112233", at(2026, 3, 15, 11))
        self.assertEqual(bot.load_state()["2026"]["905551112233"]["sent_at"], first.isoformat())

    def test_bot_refuses_to_start_until_json_migrated(self):
        self.state.write_text(
            '{"2026": {"905551112233": {"attempts": 1, "sent_at": "2026-03-15T10:00:00+03:00"}}}', encoding="utf-8"
        )
        with self.assertRaises(ConfigError):
            bot.ensure_ready()
        bot.migrate_json()
        bot.ensure_ready()
        self.assertFalse(self.state.exists())
        self.assertTrue((self.tmp / "sent.json.bak").exists())
        self.assertTrue(bot.load_state()["2026"]["905551112233"]["sent_at"])

    def test_migration_does_not_erase_newer_send(self):
        bot.record_attempt("905551112233", at(2026, 3, 15))
        bot.mark_sent("905551112233", at(2026, 3, 15))
        self.state.write_text('{"2026": {"905551112233": {"attempts": 1, "sent_at": null}}}', encoding="utf-8")
        bot.migrate_json()
        self.assertTrue(bot.load_state()["2026"]["905551112233"]["sent_at"])

    def test_broken_json_is_rejected(self):
        self.state.write_text("{bozuk", encoding="utf-8")
        with self.assertRaises(ConfigError):
            bot.migrate_json()
        self.assertTrue(self.state.exists())   # dosya yerinde kalır


class HazirMesajlar(unittest.TestCase):
    def setUp(self):
        self.file = Path(tempfile.mkdtemp()) / "mesajlar.txt"
        for name, value in (("MESSAGES_FILE", self.file), ("STATE_FILE", self.file.with_name("sent.json"))):
            p = mock.patch.object(bot, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_shipped_file_is_valid(self):
        self.assertEqual(len(bot.load_messages(Path(bot.__file__).parent / "mesajlar.txt")), 3)

    def test_comments_and_blank_lines_are_skipped(self):
        self.file.write_text("# açıklama\n\n  İyi ki doğdun {name}! 🎂  \n", encoding="utf-8")
        self.assertEqual(bot.load_messages(), ["İyi ki doğdun {name}! 🎂"])
        self.assertEqual(bot.build_message(bot.Contact("Ayşe", "905554445566", 5, 11)), "İyi ki doğdun Ayşe! 🎂")

    def test_bad_or_empty_file_stops_the_bot(self):
        for text, expected in (("ok {name}\nmerhaba {isim}\n", "satır 2"), ("# sadece açıklama\n", "hiç mesaj yok")):
            self.file.write_text(text, encoding="utf-8")
            with self.assertRaisesRegex(ConfigError, expected):
                bot.ensure_ready()
        self.file.unlink()
        with self.assertRaisesRegex(ConfigError, "okunamadı"):
            bot.ensure_ready()


class ConsoleFilter(unittest.TestCase):
    def test_only_send_results_logout_and_qr_reach_terminal(self):
        shown = [
            "2026-12-12 10:00:00,000 INFO GÖNDERİLDİ: Ali (905551112233) tarih=2026-12-12\n",
            "2026-12-12 10:00:00,000 ERROR Gönderilemedi: Ali (905551112233)\n",
            "2026-12-12 10:00:00,000 INFO Got 401: logged out from another device connect failure\n",
            "HATA: Veritabanında aktif kişi yok.\n",
            "█▀▀▀▀▀█ ▄▀▄ █▀▀▀▀▀█\n",
        ]
        hidden = [
            "2026-12-12 10:00:00,000 WARNING Error decrypting message 3EB0 from 1581@lid: no session found\n",
            "[ERROR] 2026-12-12T10:25:45+03:00 SessionCipher.go:319 ▶  Unable to verify ciphertext mac\n",
            "Press Ctrl+C to exit\n",
            "2026-12-12 10:00:00,000 INFO WhatsApp'a bağlandı.\n",
            "\n",
        ]
        self.assertTrue(all(bot.show_on_console(l) for l in shown))
        self.assertFalse(any(bot.show_on_console(l) for l in hidden))


if __name__ == "__main__":
    unittest.main()
