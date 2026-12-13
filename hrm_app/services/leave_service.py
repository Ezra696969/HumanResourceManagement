"""Menghubungkan cuti yang disetujui ke tabel absensi (attendance_logs)."""
import sqlite3
from typing import Any

from hrm_app.database import db_session
from hrm_app.services.workdays import parse_date, working_days

LEAVE_TYPE_LABELS = {
    "TAHUNAN": "Cuti tahunan",
    "SAKIT": "Sakit",
    "MELAHIRKAN": "Cuti melahirkan",
    "KHUSUS": "Cuti khusus",
}


def attendance_status_for_leave(leave_type: str) -> str:
    return "SAKIT" if str(leave_type).upper() == "SAKIT" else "CUTI"


def write_leave_to_attendance(conn: sqlite3.Connection, leave: Any) -> int:
    """Mencatat tiap hari kerja dalam rentang cuti sebagai CUTI/SAKIT (sumber INTERNAL).

    Baris absensi di tanggal yang sama ditimpa karena keputusan cuti lebih kuat
    dari catatan manual. Mengembalikan jumlah hari yang ditulis.
    """
    status = attendance_status_for_leave(leave["leave_type"])
    label = LEAVE_TYPE_LABELS.get(str(leave["leave_type"]).upper(), "Cuti")
    note = f"{label} disetujui (#{leave['id']}): {leave['reason']}"
    days = working_days(parse_date(leave["start_date"]), parse_date(leave["end_date"]))
    for d in days:
        conn.execute(
            """
            INSERT INTO attendance_logs (employee_id, work_date, status, shift_code, regular_hours,
                                         overtime_hours, source, note, leave_request_id)
            VALUES (?, ?, ?, 'SHIFT_1', 0.0, 0.0, 'INTERNAL', ?, ?)
            ON CONFLICT(employee_id, work_date, source)
            DO UPDATE SET status = excluded.status, regular_hours = 0.0, overtime_hours = 0.0,
                          note = excluded.note, leave_request_id = excluded.leave_request_id
            """,
            (leave["employee_id"], d.isoformat(), status, note, leave["id"]),
        )
    return len(days)


def sync_approved_leaves_to_attendance() -> int:
    """Mengisi absensi untuk cuti APPROVED lama yang belum tercatat (dipanggil saat startup)."""
    written = 0
    with db_session() as conn:
        leaves = conn.execute(
            """
            SELECT l.* FROM leave_requests l
            WHERE l.status = 'APPROVED'
              AND NOT EXISTS (SELECT 1 FROM attendance_logs a WHERE a.leave_request_id = l.id)
            """
        ).fetchall()
        for lv in leaves:
            try:
                written += write_leave_to_attendance(conn, lv)
            except ValueError:
                continue  # tanggal rusak di data lama: lewati, jangan gagalkan startup
    return written
