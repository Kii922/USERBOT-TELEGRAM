import os
from dotenv import load_dotenv

load_dotenv()

# Telegram API credentials (dari https://my.telegram.org)
def _to_int(value, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


API_ID = _to_int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "").strip()

# Timezone
TIMEZONE = os.getenv("TIMEZONE", "Asia/Jakarta")

# Delay antar pengiriman pesan (detik)
MIN_DELAY = int(os.getenv("MIN_DELAY", "3"))
MAX_DELAY = int(os.getenv("MAX_DELAY", "7"))

# Data directory (untuk session & database)
DATA_DIR = os.getenv("DATA_DIR", "data")
os.makedirs(DATA_DIR, exist_ok=True)

# Database
DB_PATH = os.getenv("DB_PATH", os.path.join(DATA_DIR, "promo_bot.db"))

# Session name (disimpan di data dir supaya persistent)
SESSION_NAME = os.path.join(DATA_DIR, "promo_userbot")

# Token bot (opsional, dari @BotFather) untuk panel tombol interaktif.
# Telegram hanya menampilkan inline keyboard pada pesan yang dikirim akun BOT,
# bukan akun user biasa — jadi tombol butuh bot token.
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
