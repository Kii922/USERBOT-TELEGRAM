import logging
from pyrogram import Client, filters
from pyrogram.types import Message
from database import (
    add_schedule,
    get_all_schedules,
    remove_schedule,
    toggle_schedule,
    get_active_schedules,
    get_groups_by_cluster,
)
from sender import send_to_groups
from auth import authorize
from days import norm_days, label_days

logger = logging.getLogger(__name__)


def register_schedule_handlers(app: Client):
    """Register handlers untuk schedule otomatis."""

    @app.on_message(filters.command("schedule", prefixes="/") & (filters.me | filters.private))
    @authorize()
    async def handle_schedule(client: Client, message: Message):
        parts = message.text.split(maxsplit=4)
        subcommand = parts[1].lower() if len(parts) > 1 else "list"

        if subcommand == "list":
            await _list_schedules(message)
        elif subcommand == "add":
            await _add_schedule(message, parts)
        elif subcommand == "remove":
            await _remove_schedule(message, parts)
        elif subcommand == "on":
            await _toggle_schedule(message, parts, active=True)
        elif subcommand == "off":
            await _toggle_schedule(message, parts, active=False)
        elif subcommand == "test":
            await _test_schedule(client, message, parts)
        else:
            await message.reply(
                "Gunakan: /schedule list | add [cluster] <HH:MM> <pesan> | remove <no> | on <no> | off <no> | test <no>"
            )


async def _list_schedules(message: Message):
    """Tampilkan daftar jadwal pesan dengan numbering 1,2,3..."""
    schedules = await get_all_schedules()

    if not schedules:
        await message.reply("Tidak ada jadwal. Gunakan /schedule add <HH:MM> untuk menambah.")
        return

    text = "**Daftar Jadwal Pesan:**\n\n"
    for index, (schedule_id, msg_text, time, is_active, cluster, days) in enumerate(schedules, 1):
        status = "✅" if is_active else "❌"
        preview = msg_text[:50] + "..." if len(msg_text) > 50 else msg_text
        text += f"{index}. {status} **{time}** (Cluster {cluster} · {label_days(days)}) — `{preview}`\n"

    text += "\n**Gunakan nomor urutan (1,2,3...) untuk command:**\n/schedule on <no> — Aktifkan\n/schedule off <no> — Nonaktifkan\n/schedule remove <no> — Hapus\n/schedule test <no> — Test"
    await message.reply(text)


async def _get_schedule_by_index(index: int) -> tuple | None:
    """Convert numbering (1,2,3) ke schedule ID. Return (schedule_id, msg_text, time, is_active) atau None."""
    schedules = await get_all_schedules()
    if 1 <= index <= len(schedules):
        return schedules[index - 1]  # Convert 1-based ke 0-based index
    return None


async def _add_schedule(message: Message, parts: list[str]):
    """Tambah jadwal pesan baru.

    Format:
      /schedule add <HH:MM> <pesan>                     -> Cluster 1, setiap hari
      /schedule add <cluster> <HH:MM> <pesan>           -> Cluster tertentu, setiap hari
      /schedule add <cluster> <hari> <HH:MM> <pesan>    -> hari: senin,rabu,jumat / 1,3,5 / setiap
    """
    if len(parts) < 4:
        await message.reply(
            "Gunakan: /schedule add [cluster] [hari] <HH:MM> <pesan>\n"
            "Contoh: /schedule add 09:30 Assalamualaikum\n"
            "Contoh: /schedule add 2 05:00 Promo subuh\n"
            "Contoh: /schedule add 1 senin,kamis 12:35 Promo (Cluster 1, Senin & Kamis)"
        )
        return

    tokens = list(parts[2:])
    # cari token jam (mengandung ':')
    time = None
    idx_time = None
    for i, tok in enumerate(tokens):
        if ":" in tok and tok.split(":")[0].isdigit():
            time = tok
            idx_time = i
            break
    if time is None:
        await message.reply("Format jam tidak valid. Gunakan HH:MM (contoh: 09:30)")
        return

    before = tokens[:idx_time]
    cluster = 1
    days = "all"
    for tok in before:
        low = tok.lower()
        if low.isdigit() and cluster == 1:
            cluster = int(low)
        else:
            days = norm_days(low)

    if cluster < 1:
        await message.reply("Nomor cluster minimal 1.")
        return

    try:
        hours, minutes = map(int, time.split(":"))
        if not (0 <= hours < 24 and 0 <= minutes < 60):
            raise ValueError
    except (ValueError, IndexError):
        await message.reply("Format jam tidak valid. Gunakan HH:MM (contoh: 09:30)")
        return
    schedule_time = f"{hours:02d}:{minutes:02d}"
    msg_text = " ".join(tokens[idx_time + 1:]).strip()
    if not msg_text:
        await message.reply("Pesan tidak boleh kosong.")
        return

    grup = await get_groups_by_cluster(cluster)
    sid = await add_schedule(msg_text, schedule_time, cluster, days)
    info_grup = f"{len(grup)} grup" if grup else "belum ada grup (set dulu via /cluster set)"
    await message.reply(
        f"✅ Jadwal ditambahkan!\n\n"
        f"ID: `{sid}`\n"
        f"Cluster: **{cluster}** ({info_grup})\n"
        f"Jam: **{schedule_time}**\n"
        f"Hari: **{label_days(days)}**\n"
        f"Pesan: `{msg_text}`\n\n"
        f"Bot akan mengirim ke grup Cluster {cluster} pada jam tersebut ({label_days(days)})."
    )


async def _remove_schedule(message: Message, parts: list[str]):
    """Hapus jadwal pesan."""
    if len(parts) < 3:
        await message.reply("Gunakan: /schedule remove <nomor>")
        return

    try:
        index = int(parts[2])
    except ValueError:
        await message.reply("Nomor harus angka.")
        return
    
    schedule_data = await _get_schedule_by_index(index)
    if not schedule_data:
        await message.reply(f"Jadwal nomor `{index}` tidak ditemukan.")
        return
    
    schedule_id = schedule_data[0]
    success = await remove_schedule(schedule_id)
    if success:
        await message.reply(f"✅ Jadwal nomor `{index}` dihapus.")
    else:
        await message.reply(f"Error saat menghapus jadwal nomor `{index}`.")


async def _toggle_schedule(message: Message, parts: list[str], active: bool):
    """Aktifkan atau nonaktifkan jadwal."""
    if len(parts) < 3:
        cmd = "on" if active else "off"
        await message.reply(f"Gunakan: /schedule {cmd} <nomor>")
        return

    try:
        index = int(parts[2])
    except ValueError:
        await message.reply("Nomor harus angka.")
        return

    schedule_data = await _get_schedule_by_index(index)
    if not schedule_data:
        await message.reply(f"Jadwal nomor `{index}` tidak ditemukan.")
        return
    
    schedule_id = schedule_data[0]
    success = await toggle_schedule(schedule_id, active)
    status = "diaktifkan" if active else "dinonaktifkan"
    if success:
        await message.reply(f"✅ Jadwal nomor `{index}` {status}.")
    else:
        await message.reply(f"Error saat mengupdate jadwal nomor `{index}`.")


async def _test_schedule(client: Client, message: Message, parts: list[str]):
    """Test trigger jadwal secara manual."""
    if len(parts) < 3:
        await message.reply("Gunakan: /schedule test <nomor>")
        return
    
    try:
        index = int(parts[2])
    except ValueError:
        await message.reply("Nomor harus angka.")
        return
    
    schedule_data = await _get_schedule_by_index(index)
    if not schedule_data:
        await message.reply(f"Jadwal nomor `{index}` tidak ditemukan.")
        return
    
    schedule_id, msg_text, stime, is_active, cluster, days = schedule_data
    
    if not is_active:
        await message.reply(f"Jadwal nomor `{index}` tidak aktif. Aktifkan dulu dengan /schedule on {index}")
        return
    
    # Test trigger
    status_msg = await message.reply(f"🧪 Testing jadwal {index}...\nJam: **{stime}**\nPesan: `{msg_text}`")
    
    try:
        result = await send_to_groups(client, msg_text, cluster=cluster)
        await status_msg.edit(
            f"✅ Test berhasil!\n\n"
            f"Jadwal: **{stime}** (nomor {index}, Cluster {cluster})\n"
            f"Pesan terkirim: **{len(result.success)}/{result.total}**\n"
            f"Pesan: `{msg_text}`"
        )
        logger.info(f"Manual test jadwal {index} (ID: {schedule_id}) dijalankan.")
    except Exception as e:
        await status_msg.edit(f"❌ Error: {str(e)}")
        logger.error(f"Error test jadwal {index}: {str(e)}")
