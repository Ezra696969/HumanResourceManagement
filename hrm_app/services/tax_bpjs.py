"""Kalkulator PPh 21 TER (PP 58/2023 & PMK 168/2023) dan BPJS Kesehatan / Ketenagakerjaan."""
from typing import Any

VALID_PTKP_STATUSES = ("TK/0", "TK/1", "TK/2", "TK/3", "K/0", "K/1", "K/2", "K/3")

BPJS_KES_CAP = 12_000_000
BPJS_JP_CAP = 10_547_400

BPJS_KES_EMP_RATE = 0.01
BPJS_KES_COMP_RATE = 0.04
BPJS_JHT_EMP_RATE = 0.02
BPJS_JHT_COMP_RATE = 0.037
BPJS_JP_EMP_RATE = 0.01
BPJS_JP_COMP_RATE = 0.02
BPJS_JKM_COMP_RATE = 0.003

# Tingkat risiko JKK manufaktur: lini produksi langsung berisiko sedang (0,89%), kantor/sales ringan (0,24%).
BPJS_JKK_RATES: dict[str, float] = {
    "DIRECT_LABOR": 0.0089,
    "INDIRECT_LABOR": 0.0024,
    "COMMERCIAL_SALES": 0.0024,
}

# Lapisan Tarif Efektif Bulanan (TER) resmi PP 58/2023: (batas_atas_inklusif_atau_None, tarif_persen).
TER_A_BRACKETS: tuple[tuple[int | None, float], ...] = (
    (5_400_000, 0.0),
    (5_650_000, 0.25),
    (5_950_000, 0.5),
    (6_300_000, 0.75),
    (6_750_000, 1.0),
    (7_500_000, 1.25),
    (8_550_000, 1.5),
    (9_650_000, 1.75),
    (10_050_000, 2.0),
    (10_350_000, 2.25),
    (10_700_000, 2.5),
    (11_050_000, 3.0),
    (11_600_000, 3.5),
    (12_500_000, 4.0),
    (13_750_000, 5.0),
    (15_100_000, 6.0),
    (16_950_000, 7.0),
    (19_750_000, 8.0),
    (24_150_000, 9.0),
    (26_450_000, 10.0),
    (28_000_000, 11.0),
    (30_050_000, 12.0),
    (32_400_000, 13.0),
    (35_400_000, 14.0),
    (39_100_000, 15.0),
    (43_850_000, 16.0),
    (47_800_000, 17.0),
    (51_400_000, 18.0),
    (56_300_000, 19.0),
    (62_200_000, 20.0),
    (68_600_000, 21.0),
    (77_500_000, 22.0),
    (89_000_000, 23.0),
    (103_000_000, 24.0),
    (125_000_000, 25.0),
    (157_000_000, 26.0),
    (206_000_000, 27.0),
    (337_000_000, 28.0),
    (454_000_000, 29.0),
    (550_000_000, 30.0),
    (695_000_000, 31.0),
    (910_000_000, 32.0),
    (1_400_000_000, 33.0),
    (None, 34.0),
)

TER_B_BRACKETS: tuple[tuple[int | None, float], ...] = (
    (6_200_000, 0.0),
    (6_500_000, 0.25),
    (6_850_000, 0.5),
    (7_300_000, 0.75),
    (9_200_000, 1.0),
    (10_750_000, 1.5),
    (11_250_000, 2.0),
    (11_600_000, 2.5),
    (12_600_000, 3.0),
    (13_600_000, 4.0),
    (14_950_000, 5.0),
    (16_400_000, 6.0),
    (18_450_000, 7.0),
    (21_850_000, 8.0),
    (26_000_000, 9.0),
    (27_700_000, 10.0),
    (29_350_000, 11.0),
    (31_450_000, 12.0),
    (33_950_000, 13.0),
    (37_100_000, 14.0),
    (41_100_000, 15.0),
    (45_800_000, 16.0),
    (49_500_000, 17.0),
    (53_800_000, 18.0),
    (58_500_000, 19.0),
    (64_000_000, 20.0),
    (71_000_000, 21.0),
    (80_000_000, 22.0),
    (93_000_000, 23.0),
    (109_000_000, 24.0),
    (129_000_000, 25.0),
    (163_000_000, 26.0),
    (211_000_000, 27.0),
    (374_000_000, 28.0),
    (459_000_000, 29.0),
    (555_000_000, 30.0),
    (704_000_000, 31.0),
    (957_000_000, 32.0),
    (1_405_000_000, 33.0),
    (None, 34.0),
)

TER_C_BRACKETS: tuple[tuple[int | None, float], ...] = (
    (6_600_000, 0.0),
    (6_950_000, 0.25),
    (7_350_000, 0.5),
    (7_800_000, 0.75),
    (8_850_000, 1.0),
    (9_800_000, 1.25),
    (10_950_000, 1.5),
    (11_200_000, 1.75),
    (12_050_000, 2.0),
    (12_950_000, 3.0),
    (14_150_000, 4.0),
    (15_550_000, 5.0),
    (17_050_000, 6.0),
    (19_500_000, 7.0),
    (22_700_000, 8.0),
    (26_600_000, 9.0),
    (28_100_000, 10.0),
    (30_100_000, 11.0),
    (32_600_000, 12.0),
    (35_400_000, 13.0),
    (38_900_000, 14.0),
    (43_000_000, 15.0),
    (47_400_000, 16.0),
    (51_200_000, 17.0),
    (55_800_000, 18.0),
    (60_400_000, 19.0),
    (66_700_000, 20.0),
    (74_500_000, 21.0),
    (83_200_000, 22.0),
    (95_600_000, 23.0),
    (110_400_000, 24.0),
    (134_000_000, 25.0),
    (169_000_000, 26.0),
    (221_000_000, 27.0),
    (390_000_000, 28.0),
    (463_000_000, 29.0),
    (561_000_000, 30.0),
    (709_000_000, 31.0),
    (965_000_000, 32.0),
    (1_419_000_000, 33.0),
    (None, 34.0),
)

_TER_TABLE_BY_CAT = {
    "A": TER_A_BRACKETS,
    "B": TER_B_BRACKETS,
    "C": TER_C_BRACKETS,
}


def normalize_ptkp(ptkp_status: str | None) -> str:
    """Menormalisasi kode PTKP ke standar TK/0..K/3."""
    val = str(ptkp_status or "TK/0").strip().upper()
    return val if val in VALID_PTKP_STATUSES else "TK/0"


def ter_category_for_ptkp(ptkp_status: str | None) -> str:
    """Memetakan status PTKP ke kategori TER PP 58/2023 (A, B, atau C)."""
    ptkp = normalize_ptkp(ptkp_status)
    if ptkp in ("TK/0", "TK/1", "K/0"):
        return "A"
    if ptkp in ("TK/2", "TK/3", "K/1", "K/2"):
        return "B"
    return "C"


def lookup_ter_rate_pct(category: str, taxable_gross: int) -> float:
    """Mengembalikan tarif efektif (%) PPh 21 TER berdasarkan kategori dan penghasilan bruto pajak."""
    amount = max(0, int(taxable_gross))
    if amount <= 0:
        return 0.0
    table = _TER_TABLE_BY_CAT.get(str(category or "A").upper(), TER_A_BRACKETS)
    for upper_bound, rate in table:
        if upper_bound is None or amount <= upper_bound:
            return rate
    return 34.0


def calculate_tax_and_bpjs(
    bpjs_wage_base: int,
    cash_gross: int,
    ptkp_status: str | None = "TK/0",
    labor_category: str = "INDIRECT_LABOR",
) -> dict[str, Any]:
    """Menghitung BPJS karyawan & perusahaan serta PPh 21 TER bulanan sesuai PP 58/2023 & PMK 168/2023."""
    wage_base = max(0, int(bpjs_wage_base))
    gross_cash = max(0, int(cash_gross))
    ptkp = normalize_ptkp(ptkp_status)

    kes_base = min(wage_base, BPJS_KES_CAP)
    jp_base = min(wage_base, BPJS_JP_CAP)
    jkk_rate = BPJS_JKK_RATES.get(str(labor_category or "INDIRECT_LABOR").upper(), 0.0024)

    # Potongan karyawan (mengurangi Take Home Pay)
    bpjs_kes_emp = round(kes_base * BPJS_KES_EMP_RATE)
    bpjs_jht_emp = round(wage_base * BPJS_JHT_EMP_RATE)
    bpjs_jp_emp = round(jp_base * BPJS_JP_EMP_RATE)
    bpjs_deduction = bpjs_kes_emp + bpjs_jht_emp + bpjs_jp_emp

    # Tanggungan perusahaan (non-potongan gaji karyawan)
    bpjs_kes_comp = round(kes_base * BPJS_KES_COMP_RATE)
    bpjs_jht_comp = round(wage_base * BPJS_JHT_COMP_RATE)
    bpjs_jp_comp = round(jp_base * BPJS_JP_COMP_RATE)
    bpjs_jkk_comp = round(wage_base * jkk_rate)
    bpjs_jkm_comp = round(wage_base * BPJS_JKM_COMP_RATE)
    bpjs_company_total = bpjs_kes_comp + bpjs_jht_comp + bpjs_jp_comp + bpjs_jkk_comp + bpjs_jkm_comp

    # Sesuai PMK 168/2023: premi BPJS Kes, JKK, dan JKM dibayar pemberi kerja menambah bruto pajak bulanan.
    taxable_gross = gross_cash + bpjs_kes_comp + bpjs_jkk_comp + bpjs_jkm_comp
    ter_category = ter_category_for_ptkp(ptkp)
    ter_rate_pct = lookup_ter_rate_pct(ter_category, taxable_gross)
    tax_pph21 = round(taxable_gross * ter_rate_pct / 100.0)

    return {
        "ptkp_status": ptkp,
        "ter_category": ter_category,
        "ter_rate_pct": ter_rate_pct,
        "taxable_gross": taxable_gross,
        "tax_pph21": tax_pph21,
        "bpjs_kes_emp": bpjs_kes_emp,
        "bpjs_jht_emp": bpjs_jht_emp,
        "bpjs_jp_emp": bpjs_jp_emp,
        "bpjs_deduction": bpjs_deduction,
        "bpjs_kes_comp": bpjs_kes_comp,
        "bpjs_jht_comp": bpjs_jht_comp,
        "bpjs_jp_comp": bpjs_jp_comp,
        "bpjs_jkk_comp": bpjs_jkk_comp,
        "bpjs_jkm_comp": bpjs_jkm_comp,
        "bpjs_company_total": bpjs_company_total,
        "jkk_rate_pct": round(jkk_rate * 100, 2),
    }
