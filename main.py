import asyncio
import logging
import re
import html
import sqlite3

from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher, F, BaseMiddleware
from aiogram.filters import CommandStart, CommandObject
from aiogram.types import (
    Message,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from aiogram.exceptions import TelegramBadRequest

from config import (
    BOT_TOKEN,
    PAYMENT_GROUP_ID,
    PUBLIC_CHANNEL_ID,
    SIGNAL_BOT,
    ADMIN_IDS,
)

from packages import PACKAGE_MAP
from spreadsheet import save_member


# =========================================================
# CONFIG
# =========================================================

# Urutan paket pada menu pilihan (harga & durasi dibaca dari packages.py)
PACKAGE_ORDER = ["1month", "6month", "12month", "permanent"]

PERFORMANCE_LOT = 0.01
DOLLAR_PER_PIP_LOT_001 = 0.10

TP1_PIPS = 70
TP2_PIPS = 150
SL_PIPS = 50


# =========================================================
# LOGGING
# =========================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

logger = logging.getLogger("main")


# =========================================================
# BOT
# =========================================================

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


# =========================================================
# IGNORE INCOMING GROUP MESSAGES
# =========================================================

class IgnoreGroupMessagesMiddleware(BaseMiddleware):
    """
    Abaikan pesan masuk dari group/supergroup.
    Private chat tetap dilayani untuk semua pengguna.
    """

    async def __call__(self, handler, event, data):
        chat = getattr(event, "chat", None)

        if chat and chat.type in ("group", "supergroup"):
            logger.info(
                "GROUP MESSAGE IGNORED | chat_id=%s | type=%s",
                chat.id,
                chat.type,
            )
            return None

        return await handler(event, data)


dp.message.middleware(IgnoreGroupMessagesMiddleware())


# =========================================================
# TEMPORARY USER STORAGE
# =========================================================

user_packages = {}
user_proofs = {}
user_payment_status = {}

# Pengajuan Valetax disimpan di SQLite agar tidak hilang saat proses bot restart.
VALETAX_DB_PATH = "valetax_applications.db"


def init_valetax_db():
    with sqlite3.connect(VALETAX_DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS valetax_applications (
                user_id INTEGER PRIMARY KEY,
                gmail TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        conn.commit()


def save_valetax_application(user_id: int, gmail: str, status: str = "PENDING"):
    with sqlite3.connect(VALETAX_DB_PATH) as conn:
        conn.execute("""
            INSERT INTO valetax_applications (user_id, gmail, status, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                gmail = excluded.gmail,
                status = excluded.status,
                created_at = excluded.created_at
        """, (user_id, gmail, status, datetime.now().isoformat(timespec="seconds")))
        conn.commit()


def get_valetax_application(user_id: int):
    with sqlite3.connect(VALETAX_DB_PATH) as conn:
        row = conn.execute(
            "SELECT user_id, gmail, status, created_at FROM valetax_applications WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    if not row:
        return None
    return {"user_id": row[0], "gmail": row[1], "status": row[2], "created_at": row[3]}


def update_valetax_application_status(user_id: int, status: str):
    with sqlite3.connect(VALETAX_DB_PATH) as conn:
        conn.execute(
            "UPDATE valetax_applications SET status = ? WHERE user_id = ?",
            (status, user_id),
        )
        conn.commit()


# Cache status runtime; data utama pengajuan tetap berada di SQLite.
valetax_applications = {}


# =========================================================
# PACKAGE DATA (MENGIKUTI packages.py)
# =========================================================

def get_package_data(package_key: str) -> dict:
    """
    Harga, label, dan durasi paket selalu diambil dari packages.py.
    Mengubah harga di packages.py otomatis mengubah seluruh bot.
    """

    if package_key not in PACKAGE_MAP:
        raise KeyError(f"Paket tidak ditemukan: {package_key}")

    data = dict(PACKAGE_MAP[package_key])

    data["key"] = package_key
    data["price"] = int(data["price"])
    data["days"] = int(data["days"])

    return data


def get_package_keys() -> list:
    """Paket yang ditampilkan di menu, sesuai urutan PACKAGE_ORDER."""

    keys = [key for key in PACKAGE_ORDER if key in PACKAGE_MAP]

    # Paket baru di packages.py yang belum ada di PACKAGE_ORDER
    # tetap ikut ditampilkan di akhir daftar.
    keys += [key for key in PACKAGE_MAP if key not in keys]

    return keys


def calculate_expired(days: int) -> str:
    return (datetime.now() + timedelta(days=days)).strftime("%d-%m-%Y")


# =========================================================
# VALETAX FREE MEMBERSHIP APPLICATION
# =========================================================


def get_admin_id_list() -> list:
    raw_ids = ADMIN_IDS if isinstance(ADMIN_IDS, (list, tuple, set)) else [ADMIN_IDS]
    result = []
    for item in raw_ids:
        try:
            admin_id = int(item)
            if admin_id not in result:
                result.append(admin_id)
        except (TypeError, ValueError):
            logger.warning("ADMIN_IDS tidak valid: %s", item)
    return result


async def start_valetax_application(user_id: int, chat_id: int):
    user_packages[user_id] = "1month"
    user_payment_status[user_id] = "WAITING_VALETAX_EMAIL"
    await bot.send_message(
        chat_id=chat_id,
        text=(
            "🎁 <b>AKSES GRATIS 1 BULAN — MITRA VALETAX</b>\n\n"
            "Paket ini khusus untuk mitra Valetax dan tidak memerlukan pembayaran.\n\n"
            "📧 Silakan kirim <b>alamat Gmail</b> yang terdaftar pada akun Valetax kamu.\n"
            "Admin akan memeriksa pengajuan sebelum akses diaktifkan.\n\n"
            "Contoh: <code>nama@gmail.com</code>"
        ),
        parse_mode="HTML",
    )


def is_valid_valetax_gmail(value: str) -> bool:
    value = (value or "").strip()
    return bool(re.fullmatch(
        r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@gmail\.com",
        value,
        re.IGNORECASE,
    ))


async def send_valetax_application_to_admin(user_id: int, gmail: str) -> bool:
    try:
        user = await bot.get_chat(user_id)
        first_name = getattr(user, "first_name", "") or ""
        last_name = getattr(user, "last_name", "") or ""
        full_name = html.escape((first_name + " " + last_name).strip() or "-")
        username_value = getattr(user, "username", None)
        username = f"@{html.escape(username_value)}" if username_value else "-"
    except Exception:
        logger.exception("Gagal mengambil profil Telegram user=%s", user_id)
        full_name, username = "-", "-"

    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ APPROVE", callback_data=f"vapprove_{user_id}"),
        InlineKeyboardButton(text="❌ REJECT", callback_data=f"vreject_{user_id}"),
    ]])

    admin_text = (
        "📥 <b>PENGAJUAN MITRA VALETAX</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"👤 Nama Telegram: <b>{full_name}</b>\n"
        f"Username: {username}\n"
        f"Telegram ID: <code>{user_id}</code>\n"
        f"📧 Gmail Valetax: <code>{html.escape(gmail)}</code>\n\n"
        "📦 Paket: <b>1 Bulan (Mitra Valetax)</b>\n"
        "💰 Harga: <b>GRATIS (Rp 0)</b>\n"
        "⏳ Durasi: <b>30 hari</b>\n\n"
        "🟡 <b>MENUNGGU PERSETUJUAN ADMIN</b>"
    )

    admin_ids = get_admin_id_list()
    if not admin_ids:
        raise RuntimeError("ADMIN_IDS belum diatur dengan benar di config.py")

    delivered = 0
    for admin_id in admin_ids:
        try:
            await bot.send_message(
                chat_id=admin_id,
                text=admin_text,
                reply_markup=keyboard,
                parse_mode="HTML",
            )
            delivered += 1
        except Exception:
            logger.exception("Gagal mengirim pengajuan Valetax ke admin_id=%s", admin_id)

    if delivered == 0:
        raise RuntimeError(
            "Pengajuan tidak terkirim. Pastikan admin sudah membuka bot pribadi dan menekan /start."
        )

    save_valetax_application(user_id, gmail, "PENDING")
    valetax_applications[user_id] = {"gmail": gmail, "status": "PENDING"}
    user_payment_status[user_id] = "VALETAX_PENDING"
    return True


# =========================================================
# ADMIN
# =========================================================

def is_admin(user_id: int) -> bool:
    try:
        if isinstance(ADMIN_IDS, (list, tuple, set)):
            return int(user_id) in {int(x) for x in ADMIN_IDS}

        return int(user_id) == int(ADMIN_IDS)

    except (TypeError, ValueError):
        return False


# =========================================================
# SAFE CALLBACK
# =========================================================

async def safe_callback_answer(
    callback: CallbackQuery,
    text: str = "",
    show_alert: bool = False,
):
    try:
        await callback.answer(
            text,
            show_alert=show_alert,
        )
    except Exception:
        pass


# =========================================================
# REMOVE KEYBOARD
# =========================================================

async def remove_keyboard(message: Message):
    try:
        await message.edit_reply_markup(reply_markup=None)

    except TelegramBadRequest as error:
        if "message is not modified" not in str(error).lower():
            logger.warning("Gagal menghapus keyboard: %s", error)

    except Exception as error:
        logger.warning("Gagal edit reply markup: %s", error)


# =========================================================
# FORMAT RUPIAH
# =========================================================

def format_rupiah(value) -> str:
    try:
        return f"{int(value):,}".replace(",", ".")
    except (TypeError, ValueError):
        return str(value)


# =========================================================
# FORMAT USD
# =========================================================

def format_usd(value) -> str:
    if value > 0:
        return f"+${value:.2f}"

    if value < 0:
        return f"-${abs(value):.2f}"

    return "$0.00"


# =========================================================
# FORMAT PRICE
# =========================================================

def format_price(value) -> str:
    if value is None:
        return "-"

    return f"{value:.2f}"


# =========================================================
# MONTH INDONESIA
# =========================================================

MONTHS_ID = {
    1: "Januari",
    2: "Februari",
    3: "Maret",
    4: "April",
    5: "Mei",
    6: "Juni",
    7: "Juli",
    8: "Agustus",
    9: "September",
    10: "Oktober",
    11: "November",
    12: "Desember",
}


def format_date_indonesia(date_obj) -> str:
    return (
        f"{date_obj.day} "
        f"{MONTHS_ID[date_obj.month]} "
        f"{date_obj.year}"
    )


# =========================================================
# PARSE DATE
# =========================================================

def parse_performance_date(text: str):
    patterns = [
        r"(\d{2})-(\d{2})-(\d{4})",
        r"(\d{2})/(\d{2})/(\d{4})",
        r"(\d{4})-(\d{2})-(\d{2})",
        r"(\d{4})/(\d{2})/(\d{2})",
    ]

    for pattern in patterns:
        match = re.search(pattern, text)

        if not match:
            continue

        values = [int(x) for x in match.groups()]

        try:
            if values[0] > 31:
                year, month, day = values
            else:
                day, month, year = values

            return datetime(year, month, day)

        except ValueError:
            return None

    return None


# =========================================================
# PARSE PERFORMANCE
# =========================================================

def parse_performance(text: str):
    results = []

    for raw_line in text.splitlines():
        line = raw_line.strip()

        if not line:
            continue

        line = line.replace("📅", "").replace("`", "").strip()

        # Lewati baris tanggal saja
        if re.search(r"\d{2}[-/]\d{2}[-/]\d{4}", line):
            if not re.search(r"\d{1,2}:\d{2}", line):
                continue

        # PENDING
        pending_match = re.search(
            r"(?P<time>\d{1,2}:\d{2})"
            r"\s*(?:\||-)?\s*PENDING",
            line,
            re.IGNORECASE,
        )

        if pending_match:
            results.append({
                "direction": None,
                "time": pending_match.group("time"),
                "entry": None,
                "hit_price": None,
                "result": "PENDING",
            })
            continue

        # NO SIGNAL
        no_signal_match = re.search(
            r"(?P<time>\d{1,2}:\d{2})"
            r"\s*(?:\||-)?\s*NO\s*SIGNAL",
            line,
            re.IGNORECASE,
        )

        if no_signal_match:
            results.append({
                "direction": None,
                "time": no_signal_match.group("time"),
                "entry": None,
                "hit_price": None,
                "result": "NO SIGNAL",
            })
            continue

        # SIGNAL
        signal_match = re.search(
            r"^\s*"
            r"(?P<direction>[BS])"
            r"\s+"
            r"(?P<time>\d{1,2}:\d{2})"
            r"\s*\|\s*"
            r"(?P<entry>\d+(?:\.\d+)?)"
            r"\s*\|\s*"
            r"(?P<hit>\d+(?:\.\d+)?)"
            r"\s*\|\s*"
            r"(?P<result>TP1|TP2|SL)"
            r"\s*$",
            line,
            re.IGNORECASE,
        )

        if signal_match:
            try:
                entry = float(signal_match.group("entry"))
                hit_price = float(signal_match.group("hit"))
            except (TypeError, ValueError):
                logger.warning("Harga tidak valid: %s", line)
                continue

            results.append({
                "direction": signal_match.group("direction").upper(),
                "time": signal_match.group("time"),
                "entry": entry,
                "hit_price": hit_price,
                "result": signal_match.group("result").upper(),
            })

            continue

        logger.warning("Performance line tidak dikenali: %s", line)

    return results


# =========================================================
# RESULT PIPS
# =========================================================

def get_result_pips(direction, entry, hit_price) -> int:
    try:
        direction = str(direction).upper().strip()
        entry = float(entry)
        hit_price = float(hit_price)

        if direction == "B":
            return round((hit_price - entry) * 10)

        if direction == "S":
            return round((entry - hit_price) * 10)

        return 0

    except (TypeError, ValueError):
        return 0


# =========================================================
# RESULT PNL
# =========================================================

def get_result_pnl(direction, entry, hit_price) -> float:
    return (
        get_result_pips(direction, entry, hit_price)
        * DOLLAR_PER_PIP_LOT_001
    )


# =========================================================
# BUILD PERFORMANCE
# =========================================================

def build_performance_message(
    performance,
    performance_date=None,
):
    signals = [
        item for item in performance
        if item["result"] in ("TP1", "TP2", "SL")
    ]

    total = len(signals)

    tp1_count = sum(item["result"] == "TP1" for item in signals)
    tp2_count = sum(item["result"] == "TP2" for item in signals)
    sl_count = sum(item["result"] == "SL" for item in signals)

    pending_count = sum(
        item["result"] == "PENDING" for item in performance
    )

    no_signal_count = sum(
        item["result"] == "NO SIGNAL" for item in performance
    )

    wins = tp1_count + tp2_count
    winrate = (wins / total * 100) if total else 0

    total_pips = sum(
        get_result_pips(
            item["direction"],
            item["entry"],
            item["hit_price"],
        )
        for item in signals
    )

    pnl = sum(
        get_result_pnl(
            item["direction"],
            item["entry"],
            item["hit_price"],
        )
        for item in signals
    )

    if performance_date is None:
        performance_date = datetime.now()

    date_text = format_date_indonesia(performance_date)
    lines = []

    for item in performance:
        direction = item["direction"]
        time = item["time"]
        result = item["result"]

        if result == "PENDING":
            lines.append(f"- 🕐 {time} | ⏳ <b>PENDING</b>")
            continue

        if result == "NO SIGNAL":
            lines.append(f"- 🕐 {time} | ⚪ <b>NO SIGNAL</b>")
            continue

        entry = format_price(item["entry"])
        hit_price = format_price(item["hit_price"])

        if result == "TP1":
            result_icon = "✅ TP1"
        elif result == "TP2":
            result_icon = "🏆 TP2"
        else:
            result_icon = "❌ SL"

        lines.append(
            f"{direction} 🕐 {time} | "
            f"{entry} → {hit_price} | {result_icon}"
        )

    performance_lines = "\n".join(lines)

    return f"""
📊 <b>XAU AI ASSISTANT GOLD</b>
━━━━━━━━━━━━━━━━━━
<b>PERFORMANCE {total} SIGNAL</b>

📅 <b>{date_text}</b>

{performance_lines}

━━━━━━━━━━━━━━━━━━
📈 <b>HASIL</b>

📊 Signal      : <b>{total}</b>
✅ TP1         : <b>{tp1_count}</b>
🏆 TP2         : <b>{tp2_count}</b>
❌ SL          : <b>{sl_count}</b>
⏳ Pending     : <b>{pending_count}</b>
⚪ No Signal   : <b>{no_signal_count}</b>

🎯 Winrate     : <b>{winrate:.0f}%</b>
📏 Total       : <b>{total_pips:+d} Pips</b>
💰 PNL         : <b>{format_usd(pnl)}</b>

━━━━━━━━━━━━━━━━━━
🤖 <b>AI ASSISTANT GOLD</b>

Analisa XAUUSD berbasis AI
+ Smart Money Concept.

🚀 <b>Dapatkan signal AI Assistant Gold
secara realtime dan terstruktur.</b>
"""


# =========================================================
# PACKAGE MENU
# =========================================================

def build_package_keyboard() -> InlineKeyboardMarkup:
    rows = []

    for key in get_package_keys():
        data = get_package_data(key)

        rows.append([
            InlineKeyboardButton(
                text=(
                    f"{data['label']} - GRATIS"
                    if key == "1month"
                    else f"{data['label']} - Rp {format_rupiah(data['price'])}"
                ),
                callback_data=f"pkg_{key}",
            )
        ])

    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_package_menu(chat_id: int):
    price_lines = "\n".join(
        (
            f"• <b>{get_package_data(key)['label']}</b> : GRATIS"
            if key == "1month"
            else f"• <b>{get_package_data(key)['label']}</b> : "
                 f"Rp {format_rupiah(get_package_data(key)['price'])}"
        )
        for key in get_package_keys()
    )

    await bot.send_message(
        chat_id=chat_id,
        text=f"""
🤖 <b>XAU AI ASSISTANT GOLD</b>

Analisa XAUUSD berbasis AI
+ Smart Money Concept.

━━━━━━━━━━━━━━━━━━

📦 <b>PILIH PAKET</b>

{price_lines}

━━━━━━━━━━━━━━━━━━

Pilih paket di bawah ini.\n\n🎁 Paket 1 Bulan GRATIS khusus Mitra Valetax memerlukan verifikasi Gmail.\nPaket lainnya menggunakan pembayaran QRIS.
""",
        reply_markup=build_package_keyboard(),
        parse_mode="HTML",
    )


# =========================================================
# SEND PAYMENT QRIS
# =========================================================

async def send_payment_info(
    user_id: int,
    chat_id: int,
    package_key: str,
) -> bool:

    try:
        data = get_package_data(package_key)
    except KeyError:
        logger.warning("Paket tidak dikenali: %s", package_key)
        return False

    if package_key == "1month":
        await start_valetax_application(user_id=user_id, chat_id=chat_id)
        return True

    user_packages[user_id] = package_key
    user_proofs.pop(user_id, None)
    user_payment_status[user_id] = "WAITING_PROOF"

    price_text = format_rupiah(data["price"])

    payment_text = f"""
💳 <b>AKTIVASI SIGNAL AI</b>

━━━━━━━━━━━━━━━━━━

📦 <b>Paket</b>
{data['label']}

💰 <b>Total Pembayaran</b>
Rp {price_text}

⏳ <b>Masa Akses</b>
{data['label']} ({data['days']} hari)

━━━━━━━━━━━━━━━━━━

🤖 <b>SIGNAL AI / AI ASSISTANT</b>

Akses AI Assistant Telegram
untuk analisa XAUUSD berbasis
Smart Money Concept.

━━━━━━━━━━━━━━━━━━

📌 <b>INSTRUKSI PEMBAYARAN</b>

1️⃣ Scan QRIS di atas
2️⃣ Lakukan pembayaran Rp {price_text}
3️⃣ Screenshot bukti pembayaran
4️⃣ Kirim screenshot ke chat ini

📸 Pastikan bukti pembayaran
terlihat jelas dan nominal terbaca.

━━━━━━━━━━━━━━━━━━

⏳ Setelah bukti pembayaran dikirim,
bot akan meneruskannya kepada Admin
untuk dilakukan pengecekan.

Tidak perlu mengisi Nama, Broker,
atau Gmail.

Terima kasih telah bergabung
bersama <b>XAU AI Assistant Gold</b>.
"""

    try:
        await bot.send_photo(
            chat_id=chat_id,
            photo=FSInputFile("assets/qris.jpg"),
            caption=payment_text,
            parse_mode="HTML",
        )

        logger.info(
            "QRIS dikirim | user=%s | package=%s | price=%s",
            user_id,
            package_key,
            data["price"],
        )

        return True

    except Exception:
        logger.exception(
            "Gagal mengirim QRIS | user=%s",
            user_id,
        )
        return False


# =========================================================
# START
# - /start 1month | 6month | 12month | permanent
#   langsung mengirim QRIS sesuai paket dari landing page.
# - /start tanpa parameter menampilkan menu paket.
# =========================================================

@dp.message(CommandStart())
async def start(message: Message, command: CommandObject):
    user = message.from_user
    payload = (command.args or "").strip()

    logger.info(
        "START diterima | user_id=%s | username=%s | payload=%s",
        user.id,
        user.username,
        payload or "-",
    )

    if payload in PACKAGE_MAP:
        sent = await send_payment_info(
            user_id=user.id,
            chat_id=message.chat.id,
            package_key=payload,
        )

        if not sent:
            await message.answer(
                """
⚠️ <b>PROSES BELUM BERHASIL</b>

Terjadi kendala saat memproses pilihan paket.

Silakan tekan /start untuk mencoba kembali.
""",
                parse_mode="HTML",
            )

        return

    # Tanpa parameter, atau parameter tidak dikenali
    # (contoh: "landing") -> tampilkan menu paket.
    await send_package_menu(message.chat.id)


# =========================================================
# PILIH PAKET DARI MENU
# =========================================================

@dp.callback_query(F.data.startswith("pkg_"))
async def choose_package(callback: CallbackQuery):
    package_key = callback.data.split("_", 1)[1]

    if package_key not in PACKAGE_MAP:
        await safe_callback_answer(
            callback,
            "Paket tidak tersedia. Gunakan /start.",
            True,
        )
        return

    await safe_callback_answer(callback)

    sent = await send_payment_info(
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        package_key=package_key,
    )

    if not sent:
        await callback.message.answer(
            """
⚠️ <b>PROSES BELUM BERHASIL</b>

Silakan tekan /start untuk mencoba kembali.
""",
            parse_mode="HTML",
        )


# =========================================================
# UPLOAD REQUEST
# =========================================================

@dp.callback_query(F.data == "upload")
async def upload_request(callback: CallbackQuery):
    await callback.message.answer(
        """
📸 <b>UPLOAD BUKTI PEMBAYARAN</b>

Silakan kirim screenshot atau foto
bukti pembayaran QRIS ke chat ini.

Pastikan nominal dan bukti pembayaran
terlihat jelas.

Setelah dikirim, bukti akan diteruskan
kepada Admin.
""",
        parse_mode="HTML",
    )

    await safe_callback_answer(
        callback,
        "Silakan upload bukti pembayaran",
    )


# =========================================================
# RECEIVE PAYMENT PROOF
# =========================================================

@dp.message(F.photo)
async def receive_payment(message: Message):
    user_id = message.from_user.id
    package_key = user_packages.get(user_id)

    if not package_key:
        await message.answer(
            """
⚠️ <b>PEMBAYARAN BELUM DIMULAI</b>

Silakan tekan /start untuk memilih paket
dan menerima QRIS pembayaran.
""",
            parse_mode="HTML",
        )
        return

    if package_key == "1month":
        await message.answer(
            "Paket Mitra Valetax tidak memerlukan bukti pembayaran. Silakan kirim Gmail Valetax kamu.",
        )
        return

    try:
        data = get_package_data(package_key)
    except Exception:
        await message.answer(
            "❌ Data pembayaran tidak ditemukan. Silakan tekan /start."
        )
        return

    proof = message.photo[-1].file_id
    user_proofs[user_id] = proof
    user_payment_status[user_id] = "PROOF_SENT"

    username = (
        f"@{message.from_user.username}"
        if message.from_user.username
        else "-"
    )

    full_name = message.from_user.full_name or "-"

    admin_keyboard = InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(
                text="✅ APPROVE",
                callback_data=f"approve_{user_id}",
            ),
            InlineKeyboardButton(
                text="❌ REJECT",
                callback_data=f"reject_{user_id}",
            ),
        ]]
    )

    admin_text = f"""
📥 <b>PAYMENT VERIFICATION</b>

━━━━━━━━━━━━━━━━━━

👤 <b>DATA USER</b>

Nama Telegram:
<b>{html.escape(full_name)}</b>

Username:
<b>{html.escape(username)}</b>

Telegram ID:
<code>{user_id}</code>

━━━━━━━━━━━━━━━━━━

📦 <b>PAKET</b>
{data['label']}

💰 <b>TOTAL</b>
Rp {format_rupiah(data['price'])}

⏳ <b>MASA AKSES</b>
{data['days']} hari

🤖 <b>AKSES</b>
Signal AI / AI Assistant Only

━━━━━━━━━━━━━━━━━━

📸 <b>Bukti pembayaran terlampir.</b>

🟡 <b>MENUNGGU PERSETUJUAN ADMIN</b>

Silakan periksa bukti pembayaran
sebelum memilih tindakan.
"""

    try:
        await bot.send_photo(
            chat_id=PAYMENT_GROUP_ID,
            photo=proof,
            caption=admin_text,
            reply_markup=admin_keyboard,
            parse_mode="HTML",
        )

        logger.info(
            "Payment proof dikirim | user=%s | package=%s | price=%s",
            user_id,
            package_key,
            data["price"],
        )

    except Exception:
        logger.exception(
            "Gagal mengirim payment proof | user=%s",
            user_id,
        )

        user_payment_status[user_id] = "WAITING_PROOF"

        await message.answer(
            """
❌ <b>BUKTI BELUM BERHASIL DIKIRIM KE ADMIN</b>

Terjadi kendala saat meneruskan bukti pembayaran.
Silakan coba kirim ulang screenshot pembayaran.
""",
            parse_mode="HTML",
        )
        return

    await message.answer(
        """
✅ <b>BUKTI PEMBAYARAN DITERIMA</b>

━━━━━━━━━━━━━━━━━━

Transaksi kamu sedang diperiksa.

🟡 <b>Pembayaran menunggu persetujuan Admin.</b>

Mohon tunggu konfirmasi dari Admin.

Tidak perlu mengirim data tambahan
seperti Nama, Broker, atau Gmail.
""",
        parse_mode="HTML",
    )


# =========================================================
# TEXT MESSAGE HANDLER
# =========================================================

@dp.message(F.text & ~F.text.startswith("/"))
async def text_message_handler(message: Message):
    user_id = message.from_user.id
    text_value = (message.text or "").strip()
    status = user_payment_status.get(user_id)

    # Admin dapat mengirim data performance melalui chat pribadi.
    if is_admin(user_id):
        await process_performance_message(message)
        return

    if status == "WAITING_VALETAX_EMAIL":
        if not is_valid_valetax_gmail(text_value):
            await message.answer(
                """⚠️ <b>FORMAT GMAIL TIDAK VALID</b>

Silakan kirim Gmail yang terdaftar pada akun Valetax.
Contoh: <code>nama@gmail.com</code>""",
                parse_mode="HTML",
            )
            return

        try:
            sent = await send_valetax_application_to_admin(user_id, text_value)
        except Exception:
            logger.exception("Gagal memproses pengajuan Valetax | user=%s", user_id)
            sent = False

        if not sent:
            await message.answer(
                """❌ <b>PENGAJUAN BELUM BERHASIL DIKIRIM</b>

Terjadi kendala saat menghubungi Admin. Silakan coba kirim ulang Gmail kamu.""",
                parse_mode="HTML",
            )
            return

        await message.answer(
            """✅ <b>PENGAJUAN BERHASIL DIKIRIM</b>

📦 Paket: <b>1 Bulan GRATIS</b>
🤝 Program: <b>Mitra Valetax</b>

Gmail kamu sudah dikirim kepada Admin untuk verifikasi.
🟡 <b>Status: MENUNGGU PERSETUJUAN ADMIN</b>

Kamu akan menerima notifikasi setelah pengajuan diproses.""",
            parse_mode="HTML",
        )
        return

    if status == "VALETAX_PENDING":
        await message.answer(
            "⏳ Pengajuan gratis Mitra Valetax kamu sedang diperiksa Admin.",
        )
        return

    if status == "VALETAX_REJECTED":
        await message.answer(
            "❌ Pengajuan Valetax kamu ditolak. Hubungi Admin atau pilih paket lain melalui /start.",
        )
        return

    if status == "WAITING_PROOF":
        await message.answer(
            "📸 Silakan kirim screenshot bukti pembayaran QRIS dalam bentuk foto.",
        )
        return

    if status == "PROOF_SENT":
        await message.answer(
            "🟡 Bukti pembayaran kamu sudah diteruskan kepada Admin. Mohon tunggu persetujuan.",
        )
        return

    await message.answer("Silakan tekan /start untuk memilih paket.")


# =========================================================
# VALETAX ADMIN APPROVE / REJECT
# =========================================================

@dp.callback_query(F.data.startswith("vapprove_"))
async def approve_valetax(callback: CallbackQuery):
    admin_id = callback.from_user.id
    if not is_admin(admin_id):
        await safe_callback_answer(callback, "Kamu tidak memiliki izin Admin.", True)
        return

    try:
        user_id = int(callback.data.split("_", 1)[1])
    except (ValueError, IndexError):
        await safe_callback_answer(callback, "Data pengajuan tidak valid.", True)
        return

    application = get_valetax_application(user_id)
    if not application or application["status"] != "PENDING":
        await safe_callback_answer(callback, "Pengajuan tidak ditemukan atau sudah diproses.", True)
        return

    update_valetax_application_status(user_id, "PROCESSING")
    gmail = application["gmail"]
    now = datetime.now()
    expired_date = now + timedelta(days=30)

    try:
        user = await bot.get_chat(user_id)
        username = getattr(user, "username", None) or ""
        first_name = getattr(user, "first_name", "") or ""
        last_name = getattr(user, "last_name", "") or ""
        full_name = (first_name + " " + last_name).strip()

        member_data = {
            "telegram_id": user_id,
            "username": username,
            "nama": full_name,
            "paket": "1 Bulan (Mitra Valetax - GRATIS)",
            "harga": 0,
            "register": now.strftime("%d-%m-%Y"),
            "expired": expired_date.strftime("%d-%m-%Y"),
            "status": "ACTIVE",
        }

        saved = await asyncio.to_thread(save_member, member_data)
        if saved is False:
            raise RuntimeError("save_member mengembalikan False")

    except Exception as error:
        logger.exception("Gagal menyimpan member Valetax | user=%s", user_id)
        update_valetax_application_status(user_id, "PENDING")
        await safe_callback_answer(callback, "Gagal menyimpan ke Google Sheets.", True)
        await callback.message.answer(
            f"❌ <b>AKTIVASI BELUM SELESAI</b>\nUser ID: <code>{user_id}</code>\nError: <code>{html.escape(str(error))}</code>",
            parse_mode="HTML",
        )
        return

    update_valetax_application_status(user_id, "APPROVED")
    valetax_applications[user_id] = {"gmail": gmail, "status": "APPROVED"}
    user_payment_status[user_id] = "APPROVED"
    user_packages[user_id] = "1month"

    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🤖 BUKA AI ASSISTANT", url=SIGNAL_BOT)
    ]])

    try:
        await bot.send_message(
            chat_id=user_id,
            text=f"""🎉 <b>PENGAJUAN DISETUJUI</b>

🤝 Program: <b>Mitra Valetax</b>
📦 Paket: <b>1 Bulan</b>
💰 Harga: <b>GRATIS</b>
⏳ Masa akses: <b>30 Hari</b>

📅 Aktivasi: {format_date_indonesia(now)}
📅 Berakhir: {format_date_indonesia(expired_date)}

✅ Membership kamu sudah aktif. Klik tombol di bawah untuk membuka AI Assistant.""",
            reply_markup=keyboard,
            parse_mode="HTML",
        )
    except Exception:
        logger.exception("Member tersimpan tetapi notifikasi gagal dikirim | user=%s", user_id)

    await remove_keyboard(callback.message)
    await callback.message.answer(
        f"""✅ <b>VALETAX APPLICATION APPROVED</b>

Telegram ID: <code>{user_id}</code>
Gmail: <code>{html.escape(gmail)}</code>
Paket: 1 Bulan | Harga: GRATIS | Durasi: 30 Hari
Status: <b>ACTIVE</b>""",
        parse_mode="HTML",
    )
    await safe_callback_answer(callback, "Pengajuan disetujui.")
    logger.info("Valetax approved | user=%s | admin=%s", user_id, admin_id)


@dp.callback_query(F.data.startswith("vreject_"))
async def reject_valetax(callback: CallbackQuery):
    admin_id = callback.from_user.id
    if not is_admin(admin_id):
        await safe_callback_answer(callback, "Kamu tidak memiliki izin Admin.", True)
        return

    try:
        user_id = int(callback.data.split("_", 1)[1])
    except (ValueError, IndexError):
        await safe_callback_answer(callback, "Data pengajuan tidak valid.", True)
        return

    application = get_valetax_application(user_id)
    if not application or application["status"] != "PENDING":
        await safe_callback_answer(callback, "Pengajuan tidak ditemukan atau sudah diproses.", True)
        return

    update_valetax_application_status(user_id, "REJECTED")
    valetax_applications[user_id] = {"gmail": application["gmail"], "status": "REJECTED"}
    user_payment_status[user_id] = "VALETAX_REJECTED"

    try:
        await bot.send_message(
            chat_id=user_id,
            text="""❌ <b>PENGAJUAN VALETAX DITOLAK</b>

Mohon maaf, pengajuan paket gratis Mitra Valetax kamu belum disetujui.
Silakan hubungi Admin untuk informasi lebih lanjut.""",
            parse_mode="HTML",
        )
    except Exception:
        logger.exception("Gagal mengirim notifikasi penolakan Valetax | user=%s", user_id)

    await remove_keyboard(callback.message)
    await callback.message.answer(
        f"❌ <b>VALETAX APPLICATION REJECTED</b>\nTelegram ID: <code>{user_id}</code>\nGmail: <code>{html.escape(application['gmail'])}</code>\nStatus: <b>REJECTED</b>",
        parse_mode="HTML",
    )
    await safe_callback_answer(callback, "Pengajuan ditolak.")
    logger.info("Valetax rejected | user=%s | admin=%s", user_id, admin_id)


# =========================================================
# APPROVE MEMBER
# =========================================================

@dp.callback_query(F.data.startswith("approve_"))
async def approve(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await safe_callback_answer(
            callback,
            "Anda bukan admin.",
            True,
        )
        return

    try:
        user_id = int(callback.data.split("_", 1)[1])
    except (ValueError, IndexError):
        await safe_callback_answer(
            callback,
            "User ID tidak valid.",
            True,
        )
        return

    package_key = user_packages.get(user_id)

    if package_key == "1month":
        await safe_callback_answer(
            callback,
            "Paket gratis Valetax harus diproses melalui tombol Valetax.",
            True,
        )
        return

    if user_payment_status.get(user_id) != "PROOF_SENT":
        await safe_callback_answer(
            callback,
            "Bukti pembayaran belum diterima atau sudah diproses.",
            True,
        )
        return

    if package_key not in PACKAGE_MAP:
        await safe_callback_answer(
            callback,
            "Data pembayaran tidak ditemukan atau sudah diproses.",
            True,
        )
        return

    # Hindari klik berulang pada tombol approval yang sama.
    if user_payment_status.get(user_id) == "APPROVED":
        await safe_callback_answer(
            callback,
            "Membership sudah diproses.",
            True,
        )
        return

    try:
        data = get_package_data(package_key)
        user = await bot.get_chat(user_id)
    except Exception:
        logger.exception(
            "Gagal mengambil data user/package | user=%s",
            user_id,
        )
        await safe_callback_answer(
            callback,
            "Gagal mengambil data user.",
            True,
        )
        return

    now = datetime.now()
    expired = calculate_expired(data["days"])

    username = user.username or ""
    full_name = user.full_name or ""

    member_data = {
        "telegram_id": user_id,
        "username": username,
        "nama": full_name,
        "paket": data["label"],
        "harga": data["price"],
        "register": now.strftime("%d-%m-%Y"),
        "expired": expired,
        "status": "ACTIVE",
    }

    try:
        saved = await asyncio.to_thread(
            save_member,
            member_data,
        )

        if saved is False:
            raise RuntimeError(
                "save_member mengembalikan False"
            )

    except Exception as error:
        logger.exception(
            "Gagal menyimpan membership | user=%s",
            user_id,
        )

        await safe_callback_answer(
            callback,
            "Gagal menyimpan membership ke Google Sheets.",
            True,
        )

        await callback.message.answer(
            f"""
❌ <b>AKTIVASI BELUM SELESAI</b>

Membership belum diaktifkan karena data
gagal disimpan ke Google Sheets.

User ID:
<code>{user_id}</code>

Error:
<code>{error}</code>
""",
            parse_mode="HTML",
        )
        return

    # Status disimpan setelah Google Sheets berhasil.
    user_payment_status[user_id] = "APPROVED"

    member_keyboard = InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(
                text="🤖 MASUK AI ASSISTANT",
                url=SIGNAL_BOT,
            )
        ]]
    )

    member_text = f"""
🎉 <b>MEMBERSHIP AKTIF</b>

━━━━━━━━━━━━━━━━━━

📦 <b>Paket</b>
{data['label']}

💰 <b>Pembayaran</b>
Rp {format_rupiah(data['price'])}

⏳ <b>Aktif Sampai</b>
{expired}

━━━━━━━━━━━━━━━━━━

🚀 <b>AKSES PREMIUM</b>

✅ Signal AI / AI Assistant Telegram
✅ Analisa XAUUSD
✅ Smart Money Concept
✅ Market Intelligence

━━━━━━━━━━━━━━━━━━

🤖 Klik tombol di bawah untuk mulai
menggunakan AI Assistant.

Selamat trading bersama
<b>XAU AI Assistant Gold</b> 🤖
"""

    try:
        await bot.send_message(
            chat_id=user_id,
            text=member_text,
            reply_markup=member_keyboard,
            parse_mode="HTML",
        )

    except Exception as error:
        logger.exception(
            "Membership tersimpan tetapi akses gagal dikirim | user=%s",
            user_id,
        )

        await callback.message.answer(
            f"""
⚠️ <b>MEMBERSHIP TERSIMPAN</b>

Data membership sudah tersimpan,
tetapi pesan akses gagal dikirim.

User ID:
<code>{user_id}</code>

Error:
<code>{error}</code>
""",
            parse_mode="HTML",
        )

    await callback.message.answer(
        f"""
✅ <b>MEMBER BERHASIL DIAKTIFKAN</b>

📦 Paket:
<b>{data['label']}</b>

💰 Harga:
<b>Rp {format_rupiah(data['price'])}</b>

⏳ Aktif sampai:
<b>{expired}</b>

🤖 Akses:
<b>Signal AI / AI Assistant Only</b>
""",
        parse_mode="HTML",
    )

    await remove_keyboard(callback.message)
    await safe_callback_answer(
        callback,
        "Member berhasil diaktifkan.",
    )

    user_packages.pop(user_id, None)
    user_proofs.pop(user_id, None)

    # Status APPROVED dipertahankan agar approval ganda
    # tidak memproses membership lagi.


# =========================================================
# REJECT MEMBER
# =========================================================

@dp.callback_query(F.data.startswith("reject_"))
async def reject(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await safe_callback_answer(
            callback,
            "Anda bukan admin.",
            True,
        )
        return

    try:
        user_id = int(callback.data.split("_", 1)[1])
    except (ValueError, IndexError):
        await safe_callback_answer(
            callback,
            "User ID tidak valid.",
            True,
        )
        return

    if user_payment_status.get(user_id) == "APPROVED":
        await safe_callback_answer(
            callback,
            "Membership sudah disetujui.",
            True,
        )
        return

    if user_payment_status.get(user_id) != "PROOF_SENT":
        await safe_callback_answer(
            callback,
            "Bukti pembayaran tidak ditemukan atau sudah diproses.",
            True,
        )
        return

    reject_text = """
❌ <b>PEMBAYARAN BELUM DIVERIFIKASI</b>

━━━━━━━━━━━━━━━━━━

Mohon:

📌 Periksa kembali bukti pembayaran
📌 Pastikan nominal sesuai
📌 Hubungi Admin jika membutuhkan bantuan

Admin siap membantu proses aktivasi Anda.
"""

    try:
        await bot.send_message(
            chat_id=user_id,
            text=reject_text,
            parse_mode="HTML",
        )

    except Exception as error:
        logger.warning(
            "Gagal mengirim reject ke user %s: %s",
            user_id,
            error,
        )

    await callback.message.answer(
        """
❌ <b>PAYMENT DITOLAK</b>

User telah menerima notifikasi
bahwa pembayaran belum dapat diverifikasi.
""",
        parse_mode="HTML",
    )

    await remove_keyboard(callback.message)

    await safe_callback_answer(
        callback,
        "Payment rejected",
    )

    user_packages.pop(user_id, None)
    user_proofs.pop(user_id, None)
    user_payment_status.pop(user_id, None)


# =========================================================
# ADMIN SEND MESSAGE
# =========================================================

@dp.message(F.text.startswith("/sent"))
async def sent_to_user(message: Message):
    if not is_admin(message.from_user.id):
        return

    parts = message.text.split(maxsplit=2)

    if len(parts) < 3:
        await message.answer(
            "⚠️ Format salah.\n\n"
            "Gunakan:\n"
            "<code>/sent [telegram_id] [pesan]</code>",
            parse_mode="HTML",
        )
        return

    target_id_str = parts[1]
    text_to_send = parts[2]

    if not target_id_str.isdigit():
        await message.answer(
            "⚠️ Telegram ID harus berupa angka."
        )
        return

    target_id = int(target_id_str)

    try:
        await bot.send_message(
            chat_id=target_id,
            text=text_to_send,
        )

        await message.answer(
            f"✅ <b>Pesan berhasil dikirim</b>\n\n"
            f"🆔 Target: <code>{target_id}</code>\n"
            f"💬 Isi: {text_to_send}",
            parse_mode="HTML",
        )

    except Exception as error:
        logger.exception(
            "Gagal mengirim pesan ke %s",
            target_id,
        )

        await message.answer(
            f"❌ <b>Pesan gagal dikirim</b>\n\n"
            f"🆔 Target: <code>{target_id}</code>\n"
            f"⚠️ Error: <code>{error}</code>",
            parse_mode="HTML",
        )


# =========================================================
# PERFORMANCE PROCESSOR
# =========================================================

async def process_performance_message(message: Message):
    if not is_admin(message.from_user.id):
        return

    text = message.text or ""

    if not text:
        return

    performance_date = parse_performance_date(text)
    performance = parse_performance(text)

    if not performance:
        await message.answer(
            """
⚠️ <b>FORMAT PERFORMANCE TIDAK TERBACA</b>

Gunakan format:

<code>📅 26-08-2026

S 07:00 | 4652 | 4645 | TP1
B 08:00 | 4636 | 4651 | TP2
09:00 | PENDING
10:00 | PENDING
12:00 | NO SIGNAL
B 13:00 | 4637 | 4632 | SL</code>
""",
            parse_mode="HTML",
        )
        return

    signal_count = sum(
        item["result"] in ("TP1", "TP2", "SL")
        for item in performance
    )

    logger.info(
        "Performance diterima | admin=%s | total_rows=%s "
        "| signals=%s | date=%s",
        message.from_user.id,
        len(performance),
        signal_count,
        performance_date,
    )

    final_message = build_performance_message(
        performance,
        performance_date,
    )

    cta_keyboard = InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(
                text="🚀 AKTIFKAN AI ASSISTANT GOLD",
                url=SIGNAL_BOT,
            )
        ]]
    )

    try:
        await bot.send_message(
            chat_id=PUBLIC_CHANNEL_ID,
            text=final_message,
            reply_markup=cta_keyboard,
            parse_mode="HTML",
        )

        logger.info(
            "Performance berhasil dikirim | channel=%s | signals=%s",
            PUBLIC_CHANNEL_ID,
            signal_count,
        )

        date_text = (
            format_date_indonesia(performance_date)
            if performance_date
            else "Tidak diketahui"
        )

        await message.answer(
            f"""
✅ <b>PERFORMANCE TERKIRIM</b>

📅 Tanggal : <b>{date_text}</b>
📊 Signal : <b>{signal_count}</b>
📢 Channel : <code>{PUBLIC_CHANNEL_ID}</code>

Performance berhasil diposting
ke Channel Umum.
""",
            parse_mode="HTML",
        )

    except Exception as error:
        logger.exception(
            "Gagal mengirim performance ke channel."
        )

        await message.answer(
            f"""
❌ <b>GAGAL MENGIRIM PERFORMANCE</b>

⚠️ Error:
<code>{error}</code>

Pastikan bot sudah menjadi ADMIN
di Channel Umum dan memiliki izin posting.
""",
            parse_mode="HTML",
        )


# =========================================================
# MAIN
# =========================================================

async def main():
    init_valetax_db()
    logger.info("Database pengajuan Valetax: %s", VALETAX_DB_PATH)
    logger.info("==========================================")
    logger.info("XAU AI Assistant Bot Running")

    for key in get_package_keys():
        data = get_package_data(key)

        logger.info(
            "Paket %-10s : %-8s | Rp %s | %s hari",
            key,
            data["label"],
            format_rupiah(data["price"]),
            data["days"],
        )

    logger.info("Akses grup diskusi: NONAKTIF")
    logger.info("Paket 1 Bulan GRATIS: verifikasi Gmail Mitra Valetax")
    logger.info("Paket berbayar: verifikasi bukti QRIS")
    logger.info("Performance channel: AKTIF")
    logger.info("Public Channel ID: %s", PUBLIC_CHANNEL_ID)
    logger.info("Payment Group ID: %s", PAYMENT_GROUP_ID)
    logger.info("Admin IDs: %s", ADMIN_IDS)
    logger.info(
        "TP1 = %s Pips | TP2 = %s Pips | SL = -%s Pips",
        TP1_PIPS,
        TP2_PIPS,
        SL_PIPS,
    )
    logger.info("==========================================")

    try:
        await dp.start_polling(bot)
    finally:
        await bot.session.close()


# =========================================================
# RUN
# =========================================================

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot dihentikan manual.")
