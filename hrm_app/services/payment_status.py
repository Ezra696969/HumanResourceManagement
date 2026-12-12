"""Status pembayaran gaji per karyawan (bukan hanya per batch).

Satu karyawan yang gagal transfer (mis. rekening salah) hanya menahan barisnya sendiri;
karyawan lain di batch yang sama tetap tercatat PAID dan slip gajinya bisa diterbitkan.
"""
import sqlite3
from typing import Any, Iterable

ITEM_PAYMENT_STATUSES = ("UNPAID", "PAID", "FAILED")


def _normalize(status: Any) -> str:
    val = str(status or "").strip().upper()
    if val in ("LUNAS", "DISBURSED"):
        return "PAID"
    if val == "REJECTED":
        return "FAILED"
    return val


def apply_item_payment_status(
    conn: sqlite3.Connection,
    run_id: int,
    batch_status: str,
    lines: Iterable[dict[str, Any]] | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Memperbarui payment_status tiap baris payroll lalu menurunkan status batch.

    - Dengan `lines` (daftar {employee_code, payment_status, note}): hanya karyawan yang
      disebut yang berubah.
    - Tanpa `lines`: status batch berlaku untuk semua baris yang belum PAID.
    Status batch: PAID bila semua baris PAID, PARTIAL_PAID bila sebagian, selain itu tetap.
    """
    status = _normalize(batch_status)
    line_list = [ln for ln in (lines or []) if isinstance(ln, dict)]
    updated: list[str] = []
    unknown: list[str] = []

    if line_list:
        for ln in line_list:
            code = str(ln.get("employee_code") or ln.get("kode_karyawan") or "").strip()
            st = _normalize(ln.get("payment_status") or ln.get("status"))
            if not code or st not in ITEM_PAYMENT_STATUSES:
                continue
            row = conn.execute(
                """
                SELECT pi.id FROM payroll_items pi
                JOIN employees e ON e.id = pi.employee_id
                WHERE pi.payroll_run_id = ? AND e.employee_code = ?
                """,
                (run_id, code),
            ).fetchone()
            if not row:
                unknown.append(code)
                continue
            conn.execute(
                "UPDATE payroll_items SET payment_status = ?, payment_note = ? WHERE id = ?",
                (st, str(ln.get("note") or ln.get("reason") or note or ""), row["id"]),
            )
            updated.append(code)
    elif status in ITEM_PAYMENT_STATUSES:
        conn.execute(
            """
            UPDATE payroll_items SET payment_status = ?, payment_note = ?
            WHERE payroll_run_id = ? AND payment_status != 'PAID'
            """,
            (status, note, run_id),
        )

    counts = {
        r["payment_status"]: int(r["n"])
        for r in conn.execute(
            "SELECT payment_status, COUNT(*) AS n FROM payroll_items WHERE payroll_run_id = ? GROUP BY payment_status",
            (run_id,),
        ).fetchall()
    }
    total = sum(counts.values())
    paid = counts.get("PAID", 0)
    if total and paid == total:
        derived = "PAID"
    elif paid > 0:
        derived = "PARTIAL_PAID"
    else:
        derived = ""  # tidak ada yang lunas: status batch dibiarkan apa adanya
    return {
        "derived_batch_status": derived,
        "paid": paid,
        "failed": counts.get("FAILED", 0),
        "unpaid": counts.get("UNPAID", 0),
        "total": total,
        "updated_employees": updated,
        "unknown_employees": unknown,
    }
