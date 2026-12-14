"""WhatsApp doğum günü botu.

Kullanım:
    python bot.py              # WhatsApp'a bağlanır (ilk seferde QR okutmak gerekir.), servis gibi çalışır.
    python bot.py --dry-run    # WhatsApp'a bağlanmadan kontrol eder, hiçbir şey göndermez.
    python bot.py --dry-run --as-of "2026-03-15 10:00"   # belirli bir tarih/saatte ne olurdu?
    python bot.py --test 905XXXXXXXXX "Merhaba"          # listede OLMAYAN bir numaraya test mesajı göndermek için kullanılır.
    python bot.py --import-csv [contacts.csv]            # kişi listesini veritabanına aktarır (listeyi eşitler).
    python bot.py --migrate-json [sent.json]             # eski gönderim kayıtlarını veritabanına bir kez aktarır.
    python bot.py --list                                 # veritabanındaki aktif kişileri listeler.
    python bot.py --history 2026                         # o yılın gönderim/deneme kayıtlarını gösterir.

Veriler birthdays.db (sqlite3) içinde tutulur. contacts.csv yalnızca düzenleme içindir: değişiklikten sonra
--import-csv çalıştırılır.

GÜVENLİK KURALLARI (hepsi kodda zorunlu):
  1. Mesaj yalnızca veritabanındaki aktif kişilere ve yalnızca o kişinin doğum günü olan takvim günü gider.
  2. Gönderim penceresi SEND_FROM..SEND_UNTIL arasıdır (şu an 00:00-23:59, yani tüm gün). Pencere daraltılırsa
     kaçırılan mesaj ertelenmez, o yıl atlanır.
  3. Her göndermeden hemen önce tarih/saat yeniden kontrol edilir (gece yarısı geçilse bile yanlış güne mesaj gitmez).
  4. Aynı kişiye yılda bir kez gider. Deneme gönderimden ÖNCE kaydedilir (çökme olsa bile çift mesaj olmaz).
     Veritabanında (telefon, yıl) çifti için tek kayıt olabilir; gönderilmiş kayıt bir daha değiştirilmez.
  5. Hatalı denemeler en fazla MAX_ATTEMPTS kez, RETRY_AFTER aralıkla tekrarlanır.
  6. Günde en fazla MAX_PER_DAY mesaj gider.
  7. contacts.csv hatalıysa (kötü telefon/tarih, tekrar eden numara, bozuk mesaj) içe aktarma tümden reddedilir,
     veritabanındaki eski liste aynen kalır.
  8. --test, listedeki numaralara mesaj atmayı reddeder.
  9. sent.json henüz aktarılmamışsa bot başlamaz (eski kayıtlar kaybolup çift mesaj gitmesin diye).
  10. mesajlar.txt (hazır mesajlar) boşsa ya da {name} dışında yer tutucu içeriyorsa bot başlamaz.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import random
import sqlite3
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

BASE = Path(__file__).parent
CONTACTS_FILE = BASE / "contacts.csv"
STATE_FILE = BASE / "sent.json"       # eski biçim; yalnızca --migrate-json okur
DB_FILE = BASE / "birthdays.db"
LOG_FILE = BASE / "bot.log"
MESSAGES_FILE = BASE / "mesajlar.txt"  # hazır mesajlar: kişiye özel mesaj yoksa biri rastgele seçilir
SESSION_DB = str(BASE / "session.sqlite3")

TZ = ZoneInfo("Europe/Istanbul")
SEND_FROM = (0, 0)                    # bu saatten önce gönderilmez (00:00 = gün başı)
SEND_UNTIL = (24, 0)                  # bu saatten sonra gönderilmez (24:00 = gün sonu, yani tüm gün açık)
MAX_PER_DAY = 5                       # bir günde en fazla bu kadar mesaj
MAX_ATTEMPTS = 3                      # bir kişi için günlük en fazla deneme
RETRY_AFTER = timedelta(minutes=10)   # başarısız denemeler arası bekleme
DELAY_BETWEEN_MESSAGES = (20, 60)     # saniye; art arda mesajlar arası rastgele bekleme
CHECK_INTERVAL = 60                   # saniye; zamanlayıcı kontrol sıklığı


log = logging.getLogger("birthday-bot")

# Bot çalışırken terminalde yalnızca bunlar (ve QR kodu) görünür; bot.log her şeyi tutmaya devam eder.
# neonize'ın Go tarafı bazı uyarıları Python logging'e uğramadan doğrudan ekrana yazdığı için
# süzme, botu alt süreç olarak çalıştırıp çıktısını satır satır okuyarak yapılır.
CONSOLE_KEYWORDS = ("GÖNDERİLDİ:", "Gönderilemedi:", "logged out", "HATA:")
QR_CHARS = set("█▀▄ ")
CHILD_ENV = "BIRTHDAY_BOT_CHILD"


def show_on_console(line: str) -> bool:
    text = line.rstrip("\r\n")
    is_qr = bool(text.strip()) and set(text) <= QR_CHARS
    return is_qr or any(k in text for k in CONSOLE_KEYWORDS)


def run_filtered() -> int:
    """Botu alt süreçte çalıştırır, çıktısından yalnızca önemli satırları terminale geçirir."""
    env = {**os.environ, CHILD_ENV: "1", "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"}
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    hidden: deque[str] = deque(maxlen=30)
    try:
        for line in proc.stdout:
            if show_on_console(line):
                print(line, end="", flush=True)
            else:
                hidden.append(line)
        code = proc.wait()
    except KeyboardInterrupt:  # Ctrl+C konsoldaki alt sürece de gider
        return proc.wait()
    if code != 0:  # beklenmedik çöküşün nedeni gizlenmesin
        print(f"Bot durdu (çıkış kodu {code}). Son gizlenen satırlar:\n" + "".join(hidden), end="", flush=True)
    return code


class ConfigError(Exception):
    """contacts.csv hatalı; bu durumda hiçbir mesaj gönderilmez."""


@dataclass(frozen=True)
class Contact:
    name: str
    phone: str
    day: int
    month: int
    message: str | None = None   # None -> mesajlar.txt içinden rastgele


# ---------- Kişi listesi ----------

def normalize_phone(phone: str) -> str:
    """'+90 555 111 22 33' -> '905551112233'."""
    return "".join(ch for ch in phone if ch.isdigit())


def parse_birthday(text: str) -> tuple[int, int]:
    """'15-03' veya '15-03-1990' -> (gün, ay). Geçersizse ConfigError."""
    try:
        parts = text.strip().split("-")
        day, month = int(parts[0]), int(parts[1])
        date(2000, month, day)  # 2000 artık yıl: 29-02 geçerli sayılır
        return day, month
    except (ValueError, IndexError):
        raise ConfigError(f"Geçersiz doğum günü: {text!r} (GG-AA biçiminde olmalı)") from None


def check_template(template: str, name: str) -> None:
    try:
        template.format(name=name)
    except (KeyError, IndexError, ValueError) as e:
        raise ConfigError(
            f"{name} için mesajda geçersiz yer tutucu ({e!r}). Sadece {{name}} kullanılabilir."
        ) from None


def parse_contacts_csv(path: Path | None = None) -> list[Contact]:
    """contacts.csv'yi okur ve doğrular. Tek bir hata varsa ConfigError (hiçbir satır kabul edilmez)."""
    path = path or CONTACTS_FILE
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as e:
        raise ConfigError(f"{path.name} okunamadı: {e}") from None

    lines = text.splitlines()
    if not lines:
        return []
    # Türkçe Excel CSV'yi ';' ile kaydeder; ayracı başlıktan anla.
    delimiter = ";" if lines[0].count(";") > lines[0].count(",") else ","
    reader = csv.DictReader(lines, delimiter=delimiter)
    reader.fieldnames = [(h or "").strip().lower() for h in (reader.fieldnames or [])]
    missing = {"name", "phone", "birthday"} - set(reader.fieldnames)
    if missing:
        raise ConfigError(f"{path.name} başlığında eksik sütun(lar): {', '.join(sorted(missing))}")

    contacts: list[Contact] = []
    seen: set[str] = set()
    for lineno, row in enumerate(reader, start=2):
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue  # tamamen boş satır
        name = (row["name"] or "").strip()
        if not name:
            raise ConfigError(f"Satır {lineno}: isim boş")
        phone = normalize_phone(row["phone"] or "")
        if not (11 <= len(phone) <= 15) or phone.startswith("0"):
            raise ConfigError(
                f"Satır {lineno} ({name}): telefon ülke koduyla yazılmalı, örn. 905551112233 (bulunan: {row['phone']!r})"
            )
        if phone in seen:
            raise ConfigError(f"Satır {lineno} ({name}): {phone} numarası listede birden fazla var")
        seen.add(phone)
        day, month = parse_birthday(row["birthday"] or "")
        message = (row.get("message") or "").strip() or None
        if message:
            check_template(message, name)
        contacts.append(Contact(name, phone, day, month, message))
    return contacts


def is_birthday(contact: Contact, today: date) -> bool:
    if (contact.day, contact.month) == (today.day, today.month):
        return True
    # 29 Şubat doğumlular artık yıl olmayan yıllarda 28 Şubat'ta kutlanır
    leap = today.year % 4 == 0 and (today.year % 100 != 0 or today.year % 400 == 0)
    return (contact.day, contact.month) == (29, 2) and not leap and (today.day, today.month) == (28, 2)


def load_messages(path: Path | None = None) -> list[str]:
    """mesajlar.txt: her satır bir hazır mesaj. Boş satırlar ve # ile başlayanlar atlanır. Hatada ConfigError."""
    path = path or MESSAGES_FILE
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as e:
        raise ConfigError(f"{path.name} okunamadı: {e}") from None
    messages = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            line.format(name="x")
        except (KeyError, IndexError, ValueError) as e:
            raise ConfigError(
                f"{path.name} satır {lineno}: geçersiz yer tutucu ({e!r}). Sadece {{name}} kullanılabilir."
            ) from None
        messages.append(line)
    if not messages:
        raise ConfigError(f"{path.name} içinde hiç mesaj yok. Her satıra bir mesaj yazın.")
    return messages


def build_message(contact: Contact) -> str:
    # Dosya her gönderimde okunur: değişiklik için botu yeniden başlatmak gerekmez.
    template = contact.message or random.choice(load_messages())
    return template.format(name=contact.name)


# ---------- Veritabanı (birthdays.db) ----------

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
    id         INTEGER PRIMARY KEY,
    name       TEXT    NOT NULL CHECK (length(trim(name)) > 0),
    phone      TEXT    NOT NULL UNIQUE
                       CHECK (length(phone) BETWEEN 11 AND 15 AND phone NOT GLOB '*[^0-9]*' AND phone NOT LIKE '0%'),
    day        INTEGER NOT NULL CHECK (day BETWEEN 1 AND 31),
    month      INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    message    TEXT,
    active     INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);
-- (phone, year) birincil anahtar: aynı kişiye aynı yıl için ikinci kayıt açılamaz.
CREATE TABLE IF NOT EXISTS deliveries (
    phone        TEXT    NOT NULL,
    year         INTEGER NOT NULL,
    attempts     INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_attempt TEXT,
    sent_at      TEXT,
    PRIMARY KEY (phone, year)
);
"""


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(DB_FILE, timeout=10)
    db.execute("PRAGMA journal_mode=WAL")  # bot çalışırken --list/--history okuyabilsin
    db.executescript(SCHEMA)
    return db


def load_contacts() -> list[Contact]:
    with closing(connect()) as db:
        rows = db.execute(
            "SELECT name, phone, day, month, message FROM contacts WHERE active = 1 ORDER BY id"
        ).fetchall()
    return [Contact(*row) for row in rows]


def import_csv(path: Path | None = None) -> int:
    """CSV'yi doğrular, sonra listeyi tek transaction'da eşitler: CSV'de olmayan kişi pasif olur."""
    contacts = parse_contacts_csv(path)  # hata varsa burada durur, veritabanına dokunulmaz
    with closing(connect()) as db, db:
        db.execute("UPDATE contacts SET active = 0")
        db.executemany(
            """INSERT INTO contacts (name, phone, day, month, message) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(phone) DO UPDATE SET name = excluded.name, day = excluded.day,
                   month = excluded.month, message = excluded.message, active = 1""",
            [(c.name, c.phone, c.day, c.month, c.message) for c in contacts],
        )
    return len(contacts)


def read_state_json(path: Path) -> dict:
    raw = json.loads(path.read_text(encoding="utf-8"))
    state: dict = {}
    for year, value in raw.items():
        if isinstance(value, list):  # eski biçim: {"2026": ["905..."]}
            state[year] = {p: {"attempts": 1, "sent_at": "eski-kayit"} for p in value}
        else:
            state[year] = value
    return state


def migrate_json(path: Path | None = None) -> int:
    """sent.json kayıtlarını veritabanına aktarır, dosyayı .bak olarak saklar. Var olan kayıtlar korunur."""
    path = path or STATE_FILE
    try:
        rows = [
            (phone, int(year), e.get("attempts", 1), e.get("last_attempt"), e.get("sent_at"))
            for year, entries in read_state_json(path).items()
            for phone, e in entries.items()
        ]
    except (OSError, ValueError, AttributeError) as e:
        raise ConfigError(f"{path.name} okunamadı: {e}") from None
    with closing(connect()) as db, db:
        db.executemany(
            """INSERT INTO deliveries (phone, year, attempts, last_attempt, sent_at) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(phone, year) DO UPDATE SET
                   attempts = max(attempts, excluded.attempts),
                   last_attempt = coalesce(last_attempt, excluded.last_attempt),
                   sent_at = coalesce(sent_at, excluded.sent_at)""",
            rows,
        )
    os.replace(path, path.with_name(path.name + ".bak"))
    return len(rows)


def ensure_ready() -> None:
    """Bot başlamadan önce: eski sent.json aktarılmadan çalışmak çift mesaja yol açar."""
    if STATE_FILE.exists():
        raise ConfigError(f"{STATE_FILE.name} henüz aktarılmadı. Önce: python bot.py --migrate-json")
    load_messages()  # hatalı mesajlar.txt bot başlarken yakalansın, doğum günü gelince değil


# ---------- Durum kaydı (kim, ne zaman, kaç kez denendi) ----------

def load_state() -> dict:
    """{"2026": {"905...": {"attempts", "last_attempt", "sent_at"}}} biçiminde döner."""
    with closing(connect()) as db:
        rows = db.execute("SELECT phone, year, attempts, last_attempt, sent_at FROM deliveries").fetchall()
    state: dict = {}
    for phone, year, attempts, last_attempt, sent_at in rows:
        state.setdefault(str(year), {})[phone] = {
            "attempts": attempts, "last_attempt": last_attempt, "sent_at": sent_at,
        }
    return state


def record_attempt(phone: str, now: datetime) -> None:
    with closing(connect()) as db, db:
        db.execute(
            """INSERT INTO deliveries (phone, year, attempts, last_attempt) VALUES (?, ?, 1, ?)
               ON CONFLICT(phone, year) DO UPDATE SET attempts = attempts + 1, last_attempt = excluded.last_attempt""",
            (phone, now.year, now.isoformat()),
        )


def mark_sent(phone: str, now: datetime) -> None:
    with closing(connect()) as db, db:
        db.execute(
            "UPDATE deliveries SET sent_at = ? WHERE phone = ? AND year = ? AND sent_at IS NULL",
            (now.isoformat(), phone, now.year),
        )


def sent_on(state: dict, day: date) -> int:
    entries = state.get(str(day.year), {}).values()
    return sum(1 for e in entries if (e.get("sent_at") or "").startswith(day.isoformat()))


# ---------- Güvenlik kapısı ----------

def check_sendable(contact: Contact, now: datetime, state: dict) -> str | None:
    """None -> şimdi gönderilebilir. Aksi halde nedenini döndürür."""
    today = now.date()
    if not is_birthday(contact, today):
        return "bugün doğum günü değil"
    hm = (now.hour, now.minute)
    if hm < SEND_FROM:
        return "henüz gönderim saati değil"
    if hm >= SEND_UNTIL:
        return "gönderim penceresi kapandı (ertesi güne ertelenmez)"
    entry = state.get(str(today.year), {}).get(contact.phone, {})
    if entry.get("sent_at"):
        return "bu yıl zaten gönderildi"
    if entry.get("attempts", 0) >= MAX_ATTEMPTS:
        return f"deneme limiti doldu ({MAX_ATTEMPTS})"
    last = entry.get("last_attempt")
    if last and now - datetime.fromisoformat(last) < RETRY_AFTER:
        return "yeniden deneme için bekleniyor"
    if sent_on(state, today) >= MAX_PER_DAY:
        return f"günlük limit doldu ({MAX_PER_DAY})"
    return None


def deliver_due(
    send_fn: Callable[[str, str], None],
    now_fn: Callable[[], datetime] = lambda: datetime.now(TZ),
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Şu an gönderilmesi gereken mesajları yollar. Gönderilen telefonları döndürür."""
    contacts = load_contacts()
    allowed = {c.phone for c in contacts}
    sent: list[str] = []
    for contact in contacts:
        if check_sendable(contact, now_fn(), load_state()) is not None:
            continue
        if sent:
            sleep_fn(random.uniform(*DELAY_BETWEEN_MESSAGES))
        now = now_fn()  # bekleme sonrası (gece yarısı dahil) yeniden doğrula
        reason = check_sendable(contact, now, load_state())
        if reason is not None:
            log.warning("Atlandı (son kontrol): %s - %s", contact.name, reason)
            continue
        if contact.phone not in allowed:  # savunma amaçlı; normalde asla tetiklenmez
            log.error("Listede olmayan numara engellendi: %s", contact.phone)
            continue

        record_attempt(contact.phone, now)  # gönderimden ÖNCE kaydet
        try:
            send_fn(contact.phone, build_message(contact))
        except Exception:
            log.exception("Gönderilemedi: %s (%s)", contact.name, contact.phone)
            continue
        mark_sent(contact.phone, now)
        sent.append(contact.phone)
        log.info("GÖNDERİLDİ: %s (%s) tarih=%s", contact.name, contact.phone, now.isoformat())
    return sent


# ---------- WhatsApp ----------

def run_bot() -> None:
    from neonize.client import NewClient
    from neonize.events import ConnectedEv, DisconnectedEv
    from neonize.utils import build_jid

    client = NewClient(SESSION_DB)
    started = threading.Event()

    def send(phone: str, text: str) -> None:
        client.send_message(build_jid(phone), text)

    def scheduler() -> None:
        while True:
            try:
                deliver_due(send)
            except Exception:
                log.exception("Zamanlayıcı hatası")
            time.sleep(CHECK_INTERVAL)

    @client.event(ConnectedEv)
    def on_connected(_: NewClient, __: ConnectedEv) -> None:
        log.info("WhatsApp'a bağlandı.")
        if not started.is_set():
            started.set()
            threading.Thread(target=scheduler, daemon=True).start()

    @client.event(DisconnectedEv)
    def on_disconnected(_: NewClient, __: DisconnectedEv) -> None:
        log.warning("Bağlantı koptu, kütüphane yeniden bağlanmayı deneyecek.")

    client.connect()  # engelleyici; ilk çalıştırmada terminalde QR basar


def send_test(phone: str, text: str) -> None:
    from neonize.client import NewClient
    from neonize.events import ConnectedEv
    from neonize.utils import build_jid

    phone = normalize_phone(phone)
    if phone in {c.phone for c in load_contacts()}:
        sys.exit(f"REDDEDİLDİ: {phone} kişi listesinde. --test yalnızca listede olmayan numaralar içindir.")

    client = NewClient(SESSION_DB)

    @client.event(ConnectedEv)
    def on_connected(c: NewClient, _: ConnectedEv) -> None:
        c.send_message(build_jid(phone), text)
        log.info("Test mesajı gönderildi (%s), kapanıyor.", phone)
        time.sleep(3)
        os._exit(0)  # client.connect() engelleyici olduğu için süreci doğrudan bitiriyoruz

    client.connect()


# ---------- Komut satırı ----------

def dry_run(now: datetime) -> None:
    contacts = load_contacts()
    state = load_state()
    print(f"Zaman: {now:%Y-%m-%d %H:%M} ({TZ.key}) | Listede {len(contacts)} kişi var\n")
    will_send = 0
    for c in contacts:
        reason = check_sendable(c, now, state)
        if reason is None:
            will_send += 1
            print(f"  GÖNDERİLİR  {c.name} ({c.phone}): {build_message(c)}")
        else:
            print(f"  -           {c.name:<15} {c.day:02d}-{c.month:02d}  {reason}")
    print(f"\nToplam gönderilecek: {will_send}")


def print_contacts() -> None:
    contacts = load_contacts()
    for c in contacts:
        print(f"  {c.name:<20} {c.phone:<16} {c.day:02d}-{c.month:02d}  {'özel mesaj' if c.message else ''}")
    print(f"\nAktif kişi: {len(contacts)}")


def print_history(year: int) -> None:
    entries = load_state().get(str(year), {})
    names = {c.phone: c.name for c in load_contacts()}
    for phone, e in sorted(entries.items()):
        status = f"gönderildi {e['sent_at']}" if e["sent_at"] else f"gönderilemedi, son deneme {e['last_attempt']}"
        print(f"  {names.get(phone, '(listede yok)'):<20} {phone:<16} deneme={e['attempts']}  {status}")
    print(f"\n{year} yılında kayıt: {len(entries)}")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(LOG_FILE, encoding="utf-8")],
    )
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="hiçbir şey göndermeden kontrol et")
    ap.add_argument("--as-of", metavar="'YYYY-MM-DD HH:MM'", help="--dry-run için sahte zaman")
    ap.add_argument("--test", nargs=2, metavar=("TELEFON", "MESAJ"))
    ap.add_argument("--import-csv", nargs="?", const=str(CONTACTS_FILE), metavar="CSV",
                    help="kişi listesini veritabanına aktar")
    ap.add_argument("--migrate-json", nargs="?", const=str(STATE_FILE), metavar="JSON",
                    help="eski sent.json kayıtlarını veritabanına aktar")
    ap.add_argument("--list", action="store_true", help="aktif kişileri göster")
    ap.add_argument("--history", type=int, metavar="YIL", help="o yılın gönderim kayıtlarını göster")
    args = ap.parse_args()

    try:
        if args.import_csv:
            n = import_csv(Path(args.import_csv))
            log.info("%d kişi veritabanına aktarıldı (listede olmayanlar pasif yapıldı).", n)
        elif args.migrate_json:
            n = migrate_json(Path(args.migrate_json))
            log.info("%d gönderim kaydı veritabanına aktarıldı, dosya .bak olarak saklandı.", n)
        elif args.list:
            print_contacts()
        elif args.history:
            print_history(args.history)
        elif args.dry_run:
            ensure_ready()
            now = datetime.now(TZ)
            if args.as_of:
                now = datetime.strptime(args.as_of, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
            dry_run(now)
        elif args.test:
            send_test(*args.test)
        else:
            ensure_ready()
            contacts = load_contacts()
            if not contacts:
                raise ConfigError("Veritabanında aktif kişi yok. Önce: python bot.py --import-csv")
            if os.environ.get(CHILD_ENV) != "1":
                sys.exit(run_filtered())
            log.info("%d kişi yüklendi. Gönderim: doğum günü olan takvim günü boyunca (00:00-23:59).", len(contacts))
            run_bot()
    except ConfigError as e:
        sys.exit(f"HATA: {e}")


if __name__ == "__main__":
    main()
