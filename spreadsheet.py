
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
# GOOGLE AUTHENTICATION
# =========================================================

service_account_info = json.loads(
    os.environ["GOOGLE_SERVICE_ACCOUNT"]
)

creds = Credentials.from_service_account_info(
    service_account_info,
    scopes=SCOPES
)

client = gspread.authorize(creds)

spreadsheet = client.open_by_key(SPREADSHEET_ID)

sheet = spreadsheet.worksheet(SHEET_NAME)


# =========================================================
# CREATE / OPEN TRIALS WORKSHEET
# =========================================================

TRIAL_HEADERS = [
    "telegram_id",
    "username",
    "nama",
    "trial_started",
    "trial_expired",
    "status",
    "notified"
]


def get_trial_sheet():

    try:
        trial_sheet = spreadsheet.worksheet(
            TRIAL_SHEET_NAME
        )

    except gspread.WorksheetNotFound:

        trial_sheet = spreadsheet.add_worksheet(
            title=TRIAL_SHEET_NAME,
            rows=1000,
            cols=len(TRIAL_HEADERS)
        )

        trial_sheet.append_row(TRIAL_HEADERS)

    headers = trial_sheet.row_values(1)

    if not headers:
        trial_sheet.append_row(TRIAL_HEADERS)

    elif headers != TRIAL_HEADERS:
        raise Exception(
            "Header worksheet Trials tidak sesuai. "
            f"Header yang diperlukan: {TRIAL_HEADERS}"
        )

    return trial_sheet


trial_sheet = get_trial_sheet()


# =========================================================
# SAVE MEMBER
# =========================================================

def save_member(data):

    try:

        print("=== DATA KE GOOGLE SHEET ===")
        print(data)

        sheet.append_row([
            data.get("telegram_id", ""),
            data.get("username", ""),
            data.get("nama", ""),
            data.get("paket", ""),
            data.get("harga", ""),
            data.get("register", ""),
            data.get("expired", ""),
            data.get("status", "")
        ])

        print("[MEMBER] Berhasil disimpan.")

        return True

    except Exception as e:

        print("[MEMBER] Google Sheets Error:", e)

        return False


# =========================================================
# CHECK TELEGRAM ID
# CHECK MEMBERS AND TRIALS
# =========================================================

def has_telegram_id(telegram_id):

    target_id = str(telegram_id).strip()

    try:

        print(
            f"[TRIAL CHECK] Mengecek Telegram ID: {target_id}"
        )

        # Check paid/member records
        member_records = sheet.get_all_records()

        for row in member_records:

            existing_id = str(
                row.get("telegram_id", "")
            ).strip()

            if existing_id == target_id:

                print("[TRIAL CHECK] ID ditemukan di Members.")

                return True

        # Check trial records
        trial_records = trial_sheet.get_all_records()

        for row in trial_records:

            existing_id = str(
                row.get("telegram_id", "")
            ).strip()

            if existing_id == target_id:

                print("[TRIAL CHECK] ID ditemukan di Trials.")

                return True

        print("[TRIAL CHECK] ID belum pernah tercatat.")

        return False

    except Exception as e:

        print("[TRIAL CHECK] Gagal mengecek Google Sheets:", e)

        # Fail closed: jangan berikan trial jika Sheets gagal
        raise


# =========================================================
# GET TRIAL BY TELEGRAM ID
# =========================================================

def get_trial_by_id(telegram_id):

    target_id = str(telegram_id).strip()

    try:

        records = trial_sheet.get_all_records()

        for index, row in enumerate(records, start=2):

            existing_id = str(
                row.get("telegram_id", "")
            ).strip()

            if existing_id == target_id:

                result = dict(row)
                result["row_number"] = index

                return result

        return None

    except Exception as e:

        print("[TRIAL] Gagal membaca data:", e)

        raise


# =========================================================
# CREATE 60 MINUTE TRIAL
# =========================================================

def create_trial(data, duration_minutes=60):

    try:

        telegram_id = str(
            data.get("telegram_id", "")
        ).strip()

        if not telegram_id:
            raise ValueError("Telegram ID kosong.")

        # Double-check supaya ID tidak mendapatkan trial ulang
        if has_telegram_id(telegram_id):

            print(
                f"[TRIAL] ID {telegram_id} sudah pernah tercatat."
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

        trial_sheet.append_row([
            telegram_id,
            data.get("username", ""),
            data.get("nama", ""),
            started_text,
            expired_text,
            "ACTIVE",
            "FALSE"
        ])

        print(
            f"[TRIAL] Trial dibuat untuk {telegram_id}"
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

        records = trial_sheet.get_all_records()

        now = datetime.now(JAKARTA_TZ)

        expired_trials = []

        for index, row in enumerate(records, start=2):

            status = str(
                row.get("status", "")
            ).strip().upper()

            notified = str(
                row.get("notified", "")
            ).strip().upper()

            if status != "ACTIVE":
                continue

            if notified == "TRUE":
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
                ).replace(tzinfo=JAKARTA_TZ)

            except ValueError:

                print(
                    f"[TRIAL] Format tanggal tidak valid: {expired_text}"
                )

                continue

            if now >= expired_time:

                trial_data = dict(row)

                trial_data["row_number"] = index

                expired_trials.append(trial_data)

        return expired_trials

    except Exception as e:

        print("[TRIAL] Gagal membaca expired trials:", e)

        raise


# =========================================================
# MARK TRIAL EXPIRED AND NOTIFIED
# =========================================================

def mark_trial_expired(telegram_id):

    target_id = str(telegram_id).strip()

    try:

        records = trial_sheet.get_all_records()

        headers = trial_sheet.row_values(1)

        status_column = headers.index("status") + 1
        notified_column = headers.index("notified") + 1

        for index, row in enumerate(records, start=2):

            existing_id = str(
                row.get("telegram_id", "")
            ).strip()

            if existing_id != target_id:
                continue

            trial_sheet.update_cell(
                index,
                status_column,
                "EXPIRED"
            )

            trial_sheet.update_cell(
                index,
                notified_column,
                "TRUE"
            )

            print(
                f"[TRIAL] {target_id} berhasil diubah menjadi EXPIRED."
            )

            return True

        return False

    except Exception as e:

        print("[TRIAL] Gagal update status:", e)

        raise


# =========================================================
# GET EXPIRED GROUP MEMBERS
# =========================================================

def get_expired_group_members():

    try:

        records = sheet.get_all_records()

        expired_members = []

        today = datetime.now(JAKARTA_TZ).date()

        for row in records:

            status = str(
                row.get("status", "")
            ).strip().upper()

            if status != "ACTIVE":
                continue

            paket = str(
                row.get("paket", "")
            ).strip().lower()

            group_package = (
                "6 bulan" in paket
                or "12 bulan" in paket
                or "3 tahun" in paket
            )

            if not group_package:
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

                telegram_id = row.get("telegram_id")

                if not telegram_id:
                    continue

                expired_members.append({
                    "telegram_id": telegram_id,
                    "username": row.get("username", ""),
                    "nama": row.get("nama", ""),
                    "paket": row.get("paket", ""),
                    "expired": expired_text,
                    "status": status
                })

        print(
            f"[EXPIRED] Ditemukan {len(expired_members)} member expired."
        )

        return expired_members

    except Exception as e:

        print("[EXPIRED] Gagal membaca Google Sheets:", e)

        raise


# =========================================================
# UPDATE MEMBER STATUS
# =========================================================

def update_member_status(telegram_id, new_status):

    try:

        records = sheet.get_all_records()

        headers = sheet.row_values(1)

        if "status" not in headers:
            raise Exception("Kolom status tidak ditemukan.")

        status_column = headers.index("status") + 1

        target_id = str(telegram_id).strip()

        for index, row in enumerate(records, start=2):

            row_id = str(
                row.get("telegram_id", "")
            ).strip()

            if row_id != target_id:
                continue

            sheet.update_cell(
                index,
                status_column,
                new_status
            )

            print(
                f"[MEMBER] {target_id} -> {new_status}"
            )

            return True

        return False

    except Exception as e:

        print("[MEMBER] Gagal update status:", e)

        raise
