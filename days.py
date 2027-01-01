"""Helper parsing hari untuk jadwal mingguan."""

HARI_MAP = {
    "senin": 1, "selasa": 2, "rabu": 3, "kamis": 4, "jumat": 5, "jum'at": 5, "sabtu": 6, "minggu": 7,
    "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6, "sun": 7,
}
NAMA_HARI = {1: "Senin", 2: "Selasa", 3: "Rabu", 4: "Kamis", 5: "Jumat", 6: "Sabtu", 7: "Minggu"}


def norm_days(text: str) -> str:
    """Normalisasi input hari -> 'all' atau '1,3,5' (1=Senin .. 7=Minggu)."""
    t = (text or "all").strip().lower().replace(" ", "")
    if t in ("", "all", "setiap", "semua", "harian", "everyday", "*"):
        return "all"
    out = []
    for tok in t.split(","):
        if not tok:
            continue
        if tok in HARI_MAP:
            out.append(HARI_MAP[tok])
        elif tok.isdigit() and 1 <= int(tok) <= 7:
            out.append(int(tok))
        else:
            return "all"
    return ",".join(str(x) for x in sorted(set(out))) or "all"


def match_days(days: str, weekday: int) -> bool:
    """weekday: 1=Senin .. 7=Minggu (datetime.isoweekday())."""
    d = str(days or "all").strip()
    if d in ("", "all"):
        return True
    return str(weekday) in [x.strip() for x in d.split(",")]


def label_days(days: str) -> str:
    d = str(days or "all").strip()
    if d in ("", "all"):
        return "Setiap hari"
    return ", ".join(NAMA_HARI.get(int(x), str(x)) for x in d.split(",") if x.strip().isdigit())
