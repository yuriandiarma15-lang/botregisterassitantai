
import os
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import gspread
from google.oauth2.service_account import Credentials


# =========================================================
# GOOGLE SHEETS CONFIG
# =========================================================

SPREADSHEET_ID = "1J3_Go0MdiNaDxVl6EuA00hJMsamB35Gjq0eHEg96ZMw"

SHEET_NAME = "Members"
TRIAL_SHEET_NAME = "Trials"

JAKARTA_TZ = ZoneInfo("Asia/Jakarta")

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive"
]


# =========================================================
# WORKSHEET HEADERS
# =========================================================

MEMBER_HEADERS = [
    "telegram_id",
    "username",
    "nama",
    "broker",
    "harga",
    "register",
    "expired",
    "status",
    "referral",
    "id_wallet",
    "gmail_broker"
]

TRIAL_HEADERS = [
    "telegram_id",
    "username",
    "nama",
    "trial_started",
    "trial_expired",
    "status",
    "notified"
]


# =========================================================
# GOOGLE AUTHENTICATION
# =========================================================

try:
    service_account_info = json.loads(
        os.environ["GOOGLE_SERVICE_ACCOUNT"]
    )

    creds = Credentials.from_service_account_info(
        service_account_info,
        scopes=SCOPES
    )

    client = gspread.authorize(creds)

    spreadsheet = client.open_by_key(
        SPREADSHEET_ID
    )

    sheet = spreadsheet.worksheet(
        SHEET_NAME
    )

    print("[GOOGLE SHEETS] Connected successfully.")

except Exception as e:
    print("[GOOGLE SHEETS] Connection failed:", e)
    raise


# =========================================================
# READ WORKSHEET USING FIXED HEADERS
# =========================================================

def read_records(worksheet, expected_headers):

    try:
        all_values = worksheet.get_all_values()

        if not all_values:
            raise ValueError(
                f"Worksheet {worksheet.title} kosong."
            )

        actual_headers = [
            str(value).strip()
            for value in all_values[0]
        ]

        while actual_headers and actual_headers[-1] == "":
            actual_headers.pop()

        if actual_headers != expected_headers:
            raise ValueError(
                f"Header worksheet '{worksheet.title}' tidak sesuai.\n"
                f"Seharusnya: {expected_headers}\n"
                f"Ditemukan: {actual_headers}"
            )

        records = []

        for index, row in enumerate(all_values[1:], start=2):

            if not any(str(value).strip() for value in row):
                continue

            row_data = {}

            for col_index, header in enumerate(expected_headers):
                if col_index < len(row):
                    row_data[header] = row[col_index]
                else:
                    row_data[header] = ""

            row_data["row_number"] = index

            records.append(row_data)

        return records

    except Exception as e:
        print(
            f"[GOOGLE SHEETS] Gagal membaca "
            f"{worksheet.title}: {e}"
        )
        raise


# =========================================================
# CREATE / OPEN TRIALS WORKSHEET
# =========================================================

def get_trial_sheet():

    try:
        trial_ws = spreadsheet.worksheet(
            TRIAL_SHEET_NAME
        )

    except gspread.WorksheetNotFound:

        print("[TRIAL] Membuat worksheet Trials baru.")

        trial_ws = spreadsheet.add_worksheet(
            title=TRIAL_SHEET_NAME,
            rows=1000,
            cols=len(TRIAL_HEADERS)
        )

        trial_ws.update(
            range_name="A1:G1",
            values=[TRIAL_HEADERS]
        )

    headers = [
        str(value).strip()
        for value in trial_ws.row_values(1)
    ]

    while headers and headers[-1] == "":
        headers.pop()

    if not headers:
        trial_ws.update(
            range_name="A1:G1",
            values=[TRIAL_HEADERS]
        )

    elif headers != TRIAL_HEADERS:
        raise ValueError(
            "Header worksheet Trials tidak sesuai.\n"
            f"Seharusnya: {TRIAL_HEADERS}\n"
            f"Ditemukan: {headers}"
        )

    return trial_ws


trial_sheet = get_trial_sheet()


# =========================================================
# SAVE MEMBER
# =========================================================

def save_member(data):

    try:
        print("=== DATA KE GOOGLE SHEETS ===")
        print(data)

        row = [
            data.get("telegram_id", ""),
            data.get("username", ""),
            data.get("nama", ""),
            data.get("broker", ""),
            data.get("harga", ""),
            data.get("register", ""),
            data.get("expired", ""),
            data.get("status", ""),
            data.get("referral", ""),
            data.get("id_wallet", ""),
            data.get("gmail_broker", "")
        ]

        sheet.append_row(
            row,
            value_input_option="USER_ENTERED"
        )

        print("[MEMBER] Berhasil disimpan.")
        return True

    except Exception as e:
        print("[MEMBER] Google Sheets Error:", e)
        return False


# =========================================================
# CHECK TELEGRAM ID
# TRIALS WORKSHEET ONLY
# =========================================================

def has_telegram_id(telegram_id):

    target_id = str(telegram_id).strip()

    try:
        print(
            f"[TRIAL CHECK] Mengecek Telegram ID: {target_id}"
        )

        records = read_records(
            trial_sheet,
            TRIAL_HEADERS
        )

        for row in records:

            existing_id = str(
                row.get("telegram_id", "")
            ).strip()

            if existing_id == target_id:
                print(
                    "[TRIAL CHECK] ID ditemukan di Trials."
                )
                return True

        print(
            "[TRIAL CHECK] ID belum pernah menggunakan trial."
        )

        return False

    except Exception as e:
        print(
            "[TRIAL CHECK] Gagal membaca worksheet Trials:",
            e
        )
        raise


# =========================================================
# GET TRIAL BY TELEGRAM ID
# =========================================================

def get_trial_by_id(telegram_id):

    target_id = str(telegram_id).strip()

    try:
        records = read_records(
            trial_sheet,
            TRIAL_HEADERS
        )

        for row in records:

            existing_id = str(
                row.get("telegram_id", "")
            ).strip()

            if existing_id == target_id:
                return row

        return None

    except Exception as e:
        print("[TRIAL] Gagal membaca data:", e)
        raise


# =========================================================
# CREATE TRIAL
# =========================================================

def create_trial(data, duration_minutes=60):

    try:
        telegram_id = str(
            data.get("telegram_id", "")
        ).strip()

        if not telegram_id:
            raise ValueError("Telegram ID kosong.")

        # Cek riwayat di worksheet Trials saja.
        if has_telegram_id(telegram_id):
            print(
                f"[TRIAL] ID {telegram_id} "
                "sudah pernah tercatat di Trials."
            )
            return False

        now = datetime.now(JAKARTA_TZ)

        expired = now + timedelta(
            minutes=duration_minutes
        )

        started_text = now.strftime(
            "%Y-%m-%d %H:%M:%S"
        )

        expired_text = expired.strftime(
            "%Y-%m-%d %H:%M:%S"
        )

        trial_sheet.append_row(
            [
                telegram_id,
                data.get("username", ""),
                data.get("nama", ""),
                started_text,
                expired_text,
                "ACTIVE",
                "FALSE"
            ],
            value_input_option="USER_ENTERED"
        )

        print(
            f"[TRIAL] Trial berhasil dibuat untuk {telegram_id}"
        )

        return {
            "telegram_id": telegram_id,
            "trial_started": started_text,
            "trial_expired": expired_text,
            "status": "ACTIVE",
            "notified": "FALSE"
        }

    except Exception as e:
        print("[TRIAL] Gagal membuat trial:", e)
        raise


# =========================================================
# GET EXPIRED TRIALS
# =========================================================

def get_expired_trials():

    try:
        records = read_records(
            trial_sheet,
            TRIAL_HEADERS
        )

        now = datetime.now(JAKARTA_TZ)

        expired_trials = []

        for row in records:

            status = str(
                row.get("status", "")
            ).strip().upper()

            notified = str(
                row.get("notified", "")
            ).strip().upper()

            # Hanya proses trial ACTIVE.
            if status != "ACTIVE":
                continue

            # Jangan proses jika sudah diberi notifikasi.
            if notified in ("TRUE", "YES", "1"):
                continue

            expired_text = str(
                row.get("trial_expired", "")
            ).strip()

            if not expired_text:
                continue

            try:
                expired_time = datetime.strptime(
                    expired_text,
                    "%Y-%m-%d %H:%M:%S"
                ).replace(
                    tzinfo=JAKARTA_TZ
                )

            except ValueError:
                print(
                    f"[TRIAL] Format tanggal tidak valid: "
                    f"{expired_text}"
                )
                continue

            if now >= expired_time:
                expired_trials.append(row)

        return expired_trials

    except Exception as e:
        print(
            "[TRIAL] Gagal membaca expired trials:",
            e
        )
        raise


# =========================================================
# MARK TRIAL EXPIRED AND NOTIFIED
# =========================================================

def mark_trial_expired(trial_identifier):

    """
    Mengubah status menjadi EXPIRED dan notified TRUE.

    Bisa menerima:
    - Dictionary trial dari get_expired_trials()
      sehingga memakai row_number yang tepat.
    - Telegram ID untuk kompatibilitas fungsi lama.
    """

    try:
        row_number = None
        target_id = None

        if isinstance(trial_identifier, dict):

            row_number = trial_identifier.get(
                "row_number"
            )

            target_id = str(
                trial_identifier.get("telegram_id", "")
            ).strip()

        else:
            target_id = str(
                trial_identifier
            ).strip()

        # ---------------------------------------------
        # Tentukan baris yang akan diubah.
        # ---------------------------------------------

        if row_number is None:

            records = read_records(
                trial_sheet,
                TRIAL_HEADERS
            )

            for row in records:

                existing_id = str(
                    row.get("telegram_id", "")
                ).strip()

                if existing_id != target_id:
                    continue

                status = str(
                    row.get("status", "")
                ).strip().upper()

                notified = str(
                    row.get("notified", "")
                ).strip().upper()

                if status == "EXPIRED" and notified == "TRUE":
                    return True

                row_number = row["row_number"]
                break

        if not row_number:
            print(
                f"[TRIAL] Baris tidak ditemukan untuk ID {target_id}"
            )
            return False

        # ---------------------------------------------
        # Periksa status terbaru sebelum update.
        # ---------------------------------------------

        current_values = trial_sheet.row_values(
            int(row_number)
        )

        current_status = (
            current_values[5].strip().upper()
            if len(current_values) > 5
            else ""
        )

        current_notified = (
            current_values[6].strip().upper()
            if len(current_values) > 6
            else ""
        )

        if (
            current_status == "EXPIRED"
            and current_notified == "TRUE"
        ):
            print(
                f"[TRIAL] Baris {row_number} "
                "sudah diproses sebelumnya."
            )
            return True

        # ---------------------------------------------
        # F = status, G = notified
        # ---------------------------------------------

        trial_sheet.update(
            range_name=f"F{row_number}:G{row_number}",
            values=[[
                "EXPIRED",
                "TRUE"
            ]]
        )

        print(
            f"[TRIAL] Baris {row_number} | "
            f"ID {target_id} berhasil diubah menjadi "
            "EXPIRED dan notified TRUE."
        )

        return True

    except Exception as e:
        print(
            "[TRIAL] Gagal update status:",
            e
        )
        raise


# =========================================================
# GET EXPIRED GROUP MEMBERS
# =========================================================

def get_expired_group_members():

    try:
        records = read_records(
            sheet,
            MEMBER_HEADERS
        )

        expired_members = []

        today = datetime.now(
            JAKARTA_TZ
        ).date()

        for row in records:

            status = str(
                row.get("status", "")
            ).strip().upper()

            if status != "ACTIVE":
                continue

            expired_text = str(
                row.get("expired", "")
            ).strip()

            if not expired_text:
                continue

            if "permanent" in expired_text.lower():
                continue

            expired_date = None

            date_formats = [
                "%d-%m-%Y",
                "%d/%m/%Y",
                "%Y-%m-%d",
                "%d-%m-%Y %H:%M:%S",
                "%d/%m/%Y %H:%M:%S",
                "%Y-%m-%d %H:%M:%S"
            ]

            for date_format in date_formats:
                try:
                    expired_date = datetime.strptime(
                        expired_text,
                        date_format
                    ).date()
                    break

                except ValueError:
                    continue

            if expired_date is None:
                continue

            if expired_date <= today:

                telegram_id = row.get(
                    "telegram_id"
                )

                if not telegram_id:
                    continue

                expired_members.append({
                    "telegram_id": telegram_id,
                    "username": row.get("username", ""),
                    "nama": row.get("nama", ""),
                    "broker": row.get("broker", ""),
                    "expired": expired_text,
                    "status": status
                })

        print(
            f"[EXPIRED] Ditemukan "
            f"{len(expired_members)} member expired."
        )

        return expired_members

    except Exception as e:
        print(
            "[EXPIRED] Gagal membaca Google Sheets:",
            e
        )
        raise


# =========================================================
# UPDATE MEMBER STATUS
# =========================================================

def update_member_status(telegram_id, new_status):

    try:
        records = read_records(
            sheet,
            MEMBER_HEADERS
        )

        target_id = str(
            telegram_id
        ).strip()

        for row in records:

            row_id = str(
                row.get("telegram_id", "")
            ).strip()

            if row_id != target_id:
                continue

            # Kolom H = status.
            sheet.update_cell(
                row["row_number"],
                8,
                new_status
            )

            print(
                f"[MEMBER] {target_id} -> {new_status}"
            )

            return True

        return False

    except Exception as e:
        print(
            "[MEMBER] Gagal update status:",
            e
        )
        raise
