import asyncio
import logging
import sys
from datetime import datetime
from zoneinfo import ZoneInfo
from pyrogram import Client
from config import API_ID, API_HASH, SESSION_NAME, BOT_TOKEN
from days import norm_days, match_days, label_days
from database import init_db, get_active_schedules, update_schedule_sent
from handlers import register_all_handlers
from auth import set_owner_id
from sender import send_to_groups

# Set timezone ke Jakarta (UTC+7)
TIMEZONE = ZoneInfo("Asia/Jakarta")

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("bot.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)

# Suppress Pyrogram invalid peer errors (happen when group is deleted/inaccessible)
logging.getLogger("pyrogram.dispatcher").addFilter(
    lambda record: "Peer id invalid" not in str(record.getMessage())
)
logging.getLogger("asyncio").addFilter(
    lambda record: "Peer id invalid" not in str(record.getMessage())
)


def _is_due(now_hm: str, schedule_time: str, max_late_minutes: int = 1) -> bool:
    """True jika jadwal HH:MM sudah jatuh tempo sekarang atau telat <= max_late_minutes.

    Toleransi ini mencegah jadwal terlewat kalau loop sempat tidur/restart lewat 1 menit.
    """
    try:
        sh, sm = map(int, schedule_time.split(":"))
        nh, nm = map(int, now_hm.split(":"))
    except (ValueError, AttributeError):
        return False
    sched = sh * 60 + sm
    now = nh * 60 + nm
    delta = (now - sched) % (24 * 60)
    return 0 <= delta <= max_late_minutes


async def schedule_checker(client: Client, owner_id: int):
    """Background task untuk check dan execute scheduled messages."""
    logger.info("⏰ Schedule checker dimulai.")
    logger.info(f"🕐 Waktu sistem (Jakarta): {datetime.now(TIMEZONE).strftime('%Y-%m-%d %H:%M:%S')}")
    last_executed = {}  # key: "id_YYYY-MM-DD" -> True

    while True:
        try:
            now = datetime.now(TIMEZONE)
            current_time = now.strftime("%H:%M")
            current_date = now.strftime("%Y-%m-%d")

            # Bersihkan catatan eksekusi hari-hari sebelumnya biar memori tidak menumpuk
            for key in [k for k in last_executed if not k.endswith(current_date)]:
                last_executed.pop(key, None)

            schedules = await get_active_schedules()

            for schedule_id, message_text, schedule_time, cluster, days in schedules:
                if not _is_due(current_time, schedule_time):
                    continue
                if not match_days(days, now.isoweekday()):
                    continue

                execution_key = f"{schedule_id}_{current_date}"
                if execution_key in last_executed:
                    continue

                # Tandai dulu supaya tidak dobel kalau loop/network lambat
                last_executed[execution_key] = True
                try:
                    logger.info(
                        f"⏰ Menjalankan jadwal {schedule_id} (cluster {cluster}, jam {schedule_time}): "
                        f"{message_text[:50]}"
                    )
                    result = await send_to_groups(client, message_text, cluster=cluster)
                    await update_schedule_sent(schedule_id)

                    notif_text = (
                        f"⏰ **Jadwal terkirim**\n"
                        f"ID: `{schedule_id}` | Cluster: **{cluster}** | Jam: **{schedule_time}** | Hari: **{label_days(days)}**\n"
                        f"Terkirim: **{len(result.success)}/{result.total}**\n"
                        f"Pesan: `{message_text[:120]}`"
                    )
                    try:
                        await client.send_message(owner_id, notif_text)
                    except Exception as notif_err:
                        logger.error(f"Gagal kirim notif schedule ke owner: {notif_err}")

                except Exception as send_err:
                    logger.error(f"Gagal menjalankan jadwal {schedule_id}: {send_err}")
                    # Izinkan retry di menit berikutnya kalau gagal
                    last_executed.pop(execution_key, None)

        except Exception as e:
            logger.error(f"Error di schedule_checker: {str(e)}")

        await asyncio.sleep(10)


async def main():
    # Validasi konfigurasi
    if not API_ID or not API_HASH:
        logger.error(
            "API_ID dan API_HASH belum diatur!\n"
            "1. Buka https://my.telegram.org\n"
            "2. Buat aplikasi dan dapatkan API_ID + API_HASH\n"
            "3. Copy .env.example ke .env dan isi credential-nya"
        )
        sys.exit(1)

    # Inisialisasi database
    await init_db()
    logger.info("Database siap.")

    # Buat Pyrogram client (userbot)
    app = Client(
        name=SESSION_NAME,
        api_id=API_ID,
        api_hash=API_HASH,
    )

    # Start bot untuk get owner info
    await app.start()
    me = await app.get_me()
    owner_id = me.id
    logger.info(f"Bot Owner ID: {owner_id} (@{me.username or 'no username'})")
    
    # Set owner ID untuk authorization
    set_owner_id(owner_id)

    # Register semua command handlers (command teks lewat akun userbot)
    register_all_handlers(app, owner_id)

    # Panel tombol interaktif butuh akun BOT (Telegram tidak menampilkan
    # inline keyboard dari akun user biasa) -> jalankan bot client kalau ada token.
    if BOT_TOKEN:
        from handlers.ui import register_ui_handlers
        bot_app = Client(
            name="data/promo_bot",
            api_id=API_ID,
            api_hash=API_HASH,
            bot_token=BOT_TOKEN,
        )
        await bot_app.start()
        register_ui_handlers(bot_app, promo_client=app)
        logger.info("🤖 Panel tombol aktif — buka chat bot dan kirim /menu")
    else:
        logger.warning("BOT_TOKEN belum diisi: panel tombol interaktif (/menu) tidak akan tampil. "
                       "Buat bot di @BotFather lalu isi BOT_TOKEN di .env")

    # Jalankan bot
    logger.info("Memulai Promo Bot...")
    logger.info("Kirim /help di Saved Messages untuk melihat perintah.")
    logger.info("Bot berjalan! Tekan Ctrl+C untuk berhenti.")
    logger.info(f"🕐 Waktu sistem: {datetime.now(TIMEZONE).strftime('%Y-%m-%d %H:%M:%S')} (Asia/Jakarta)")
    logger.info(f"⏰ Timezone: UTC+7 (Asia/Jakarta)")

    # Jalankan schedule checker sebagai background task
    asyncio.create_task(schedule_checker(app, owner_id))

    # Keep running
    await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot dihentikan.")
