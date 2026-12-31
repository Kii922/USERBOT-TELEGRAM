import logging
from pyrogram import Client, filters
from pyrogram.types import Message
from pyrogram.enums import ChatType
from pyrogram import raw
from database import (
    add_group,
    remove_group,
    remove_all_groups,
    get_all_groups,
    add_groups_bulk,
    toggle_group,
    set_topic,
    set_group_cluster,
    get_clusters_summary,
    get_groups_by_cluster,
)
from auth import authorize

logger = logging.getLogger(__name__)


async def get_topic_id(client: Client, message: Message):
    """Ambil topic id forum dari sebuah pesan (best-effort untuk Pyrogram 2.0.106)."""
    tid = getattr(message, "message_thread_id", None) or getattr(message, "reply_to_top_message_id", None)
    if tid:
        return tid
    chat = getattr(message, "chat", None)
    if chat is None or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return None
    # Pyrogram 2.0.106 tidak expose flag forum, jadi cek dari daftar topic server:
    # pesan di dalam topic punya reply_to_message_id == id topic (root message).
    cand = getattr(message, "reply_to_message_id", None)
    if cand:
        topics = await fetch_forum_topics(client, chat.id)
        if any(t.id == cand for t in topics):
            return cand
    return None


async def fetch_forum_topics(client: Client, chat_id: int):
    """Ambil daftar topic forum (dukung Pyrogram lama & pyrofork).

    Return list objek dengan atribut .id dan .title, atau [] kalau gagal / bukan forum.
    """
    # 1) API high-level (pyrofork / pyrogram baru)
    try:
        fn = getattr(client, "get_forum_topics", None)
        if fn is not None:
            out = []
            res = fn(chat_id, limit=200)
            if res is None:
                out = []
            elif hasattr(res, "__aiter__"):
                async for t in res:
                    out.append(t)
            else:
                out = list(await res or [])
            if out:
                return out
    except Exception as e:
        logger.warning(f"Gagal ambil forum topics {chat_id} (high-level): {e}")

    # 2) fallback raw API (layer lama: channels.GetForumTopics / baru: messages.GetForumTopics)
    try:
        peer = await client.resolve_peer(chat_id)
        msg_fn = getattr(raw.functions.messages, "GetForumTopics", None)
        ch_fn = getattr(raw.functions.channels, "GetForumTopics", None)
        if msg_fn is not None:
            res = await client.invoke(msg_fn(peer=peer, offset_date=0, offset_id=0, offset_topic=0, limit=100, q=None))
        elif ch_fn is not None:
            channel = getattr(peer, "channel", None)
            if channel is None:
                return []
            res = await client.invoke(ch_fn(channel=channel, offset_date=0, offset_id=0, offset_topic=0, limit=100, q=None))
        else:
            return []
        return [t for t in (getattr(res, "topics", None) or []) if getattr(t, "title", None) is not None]
    except Exception as e:
        logger.warning(f"Gagal ambil forum topics {chat_id} (raw): {e}")
        return []


async def topic_title(client: Client, chat_id: int, topic_id: int) -> str:
    for t in await fetch_forum_topics(client, chat_id):
        if t.id == topic_id:
            return t.title or f"Topic #{topic_id}"
    return f"Topic #{topic_id}"


def register_group_handlers(app: Client):
    """Register handlers untuk manage grup target."""

    @app.on_message(filters.command("groups", prefixes="/") & (filters.me | filters.private))
    @authorize()
    async def handle_groups(client: Client, message: Message):
        parts = message.text.split(maxsplit=3)
        subcommand = parts[1].lower() if len(parts) > 1 else "list"

        if subcommand == "list":
            await _list_groups(message)
        elif subcommand == "scan":
            await _scan_groups(client, message)
        elif subcommand == "add":
            await _add_group(client, message, parts)
        elif subcommand == "remove":
            await _remove_group(message, parts)
        elif subcommand == "on":
            await _toggle(message, parts, active=True)
        elif subcommand == "off":
            await _toggle(message, parts, active=False)
        elif subcommand == "topic":
            await _set_topic(client, message, parts)
        elif subcommand == "topics":
            await _list_topics(client, message, parts)
        else:
            await message.reply(
                "Gunakan: /groups list | scan | add | remove | on | off | topic | topics"
            )

    @app.on_message(filters.command("cluster", prefixes="/") & (filters.me | filters.private))
    @authorize()
    async def handle_cluster(client: Client, message: Message):
        """Kelola cluster promosi: /cluster list | show <n> | set <chat_id> <n>"""
        parts = message.text.split(maxsplit=3)
        sub = parts[1].lower() if len(parts) > 1 else "list"

        if sub == "list":
            ringkasan = await get_clusters_summary()
            if not ringkasan:
                await message.reply("Belum ada grup target. Tambahkan dulu dengan /groups add atau /groups scan")
                return
            text = "**Daftar Cluster Promosi:**\n\n"
            for cluster, total, aktif in ringkasan:
                text += f"• Cluster **{cluster}** — {aktif}/{total} grup aktif\n"
            text += (
                "\nAtur cluster: `/cluster set <chat_id> <no_cluster>`\n"
                "Lihat grup: `/cluster show <no_cluster>`\n"
                "Jadwal per cluster: `/schedule add <no_cluster> <HH:MM> <pesan>`"
            )
            await message.reply(text)

        elif sub == "show":
            if len(parts) < 3 or not parts[2].isdigit():
                await message.reply("Gunakan: `/cluster show <no_cluster>`")
                return
            cluster = int(parts[2])
            if cluster < 1:
                await message.reply("Nomor cluster minimal 1.")
                return
            rows = await get_groups_by_cluster(cluster)
            if not rows:
                await message.reply(f"Cluster **{cluster}** belum ada grupnya.")
                return
            text = f"**Cluster {cluster}** ({len(rows)} grup):\n\n"
            for i, (chat_id, title, is_active, topic_id, topic_name) in enumerate(rows, 1):
                status = "✅" if is_active else "❌"
                text += f"{i}. {status} {title or chat_id} (ID: `{chat_id}`)\n"
                if topic_name:
                    text += f"   └─ Topic: {topic_name} (ID: `{topic_id}`)\n"
            await message.reply(text)

        elif sub == "set":
            if len(parts) < 4:
                await message.reply("Gunakan: `/cluster set <chat_id> <no_cluster>`")
                return
            try:
                chat_id = int(parts[2])
                cluster = int(parts[3])
            except ValueError:
                await message.reply("chat_id dan no_cluster harus angka.")
                return
            if cluster < 1:
                await message.reply("Nomor cluster minimal 1.")
                return
            if await set_group_cluster(chat_id, cluster):
                await message.reply(f"✅ Grup `{chat_id}` dipindahkan ke **Cluster {cluster}**.")
            else:
                await message.reply(f"Grup `{chat_id}` tidak ditemukan di daftar target.")

        else:
            await message.reply("Gunakan: /cluster list | show <no> | set <chat_id> <no>")

    @app.on_message(filters.command(["addtopic", "addtopik"], prefixes="/") & (filters.me | filters.private))
    @authorize()
    async def handle_addtopic(client: Client, message: Message):
        """Kirim /addtopic DI DALAM topic forum -> grup + topic langsung tersimpan tanpa ketik ID."""
        if message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
            await message.reply(
                "Kirim /addtopic di dalam topic forum yang mau dijadikan target.\n"
                "Atau pakai panel: /menu ➜ 🗂 Kelola Grup ➜ 🧵 Set Topic"
            )
            return

        chat_id = message.chat.id
        title = message.chat.title or ""
        topics = await fetch_forum_topics(client, chat_id)
        await add_group(chat_id, title, bool(topics))

        topic_id = await get_topic_id(client, message)
        if not topic_id:
            await message.reply(
                "Grup tersimpan, tapi topic belum terdeteksi.\n"
                "Cara termudah: /menu ➜ 🗂 Kelola Grup ➜ 🧵 Set Topic (pilih dari daftar).\n"
                "Atau balas (reply) pesan di dalam topic dengan /addtopic."
            )
            return

        tname = await topic_title(client, chat_id, topic_id)
        await set_topic(chat_id, topic_id, tname)
        await message.reply(
            f"✅ Topic tersimpan!\nGrup: **{title or chat_id}**\nTopic: **{tname}** (ID: `{topic_id}`)"
        )

    @app.on_message(filters.command("settopic", prefixes="/") & (filters.me | filters.private))
    @authorize()
    async def handle_settopic(client: Client, message: Message):
        if message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
            await message.reply("Perintah ini hanya bisa digunakan di dalam grup.")
            return

        topic_id = await get_topic_id(client, message)

        if not topic_id:
            await message.reply(
                "Jalankan /settopic di dalam topic forum yang ingin dijadikan target."
            )
            return

        chat_id = message.chat.id
        topic_name = ""

        topic_name = await topic_title(client, chat_id, topic_id)
        success = await set_topic(chat_id, topic_id, topic_name)

        if success:
            await message.reply(
                f"Topic target diset!\n"
                f"Grup: **{message.chat.title}**\n"
                f"Topic: **{topic_name or topic_id}** (ID: `{topic_id}`)"
            )
        else:
            await message.reply(
                "Grup belum ada di daftar target. Tambahkan dulu dengan /groups add"
            )


async def _add_group(client: Client, message: Message, parts: list[str]):
    if len(parts) > 2:
        try:
            chat_id = int(parts[2])
        except ValueError:
            await message.reply("ID grup harus angka.")
            return

        # Cek apakah ada topic_id di parts[3]
        topic_id = None
        if len(parts) > 3:
            try:
                topic_id = int(parts[3])
            except ValueError:
                await message.reply("Topic ID harus angka.")
                return

        try:
            chat = await client.get_chat(chat_id)
            title = chat.title or ""
            is_forum = getattr(chat, "is_forum", False) or False
        except Exception:
            title = ""
            is_forum = False

        added = await add_group(chat_id, title, is_forum)

        # Simpan topic jika ikut diberikan: /groups add <chat_id> <topic_id>
        if topic_id is not None:
            tname = await topic_title(client, chat_id, topic_id)
            await set_topic(chat_id, topic_id, tname)
            status = "ditambahkan" if added else "sudah ada (diperbarui)"
            await message.reply(
                f"Grup **{title or chat_id}** {status}!\n"
                f"Topic: **{tname}** (ID: `{topic_id}`)"
            )
        else:
            status = "ditambahkan" if added else "sudah ada (diperbarui)"
            await message.reply(f"Grup **{title or chat_id}** {status}!")

    elif message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        chat_id = message.chat.id
        is_forum = getattr(message.chat, "is_forum", False) or False

        await add_group(
            chat_id,
            message.chat.title or "",
            is_forum
        )

        topic_id = await get_topic_id(client, message)
        topic_name = ""

        if topic_id:
            topic_name = await topic_title(client, chat_id, topic_id)
            await set_topic(chat_id, topic_id, topic_name)

            await message.reply(
                f"Grup **{message.chat.title}** ditambahkan!\n"
                f"Topic: **{topic_name}** (ID: `{topic_id}`)"
            )
        else:
            await message.reply(
                f"Grup **{message.chat.title}** ditambahkan!"
            )

    else:
        await message.reply(
            "Gunakan:\n"
            "/groups add\n"
            "/groups add <chat_id>\n"
            "/groups add <chat_id> <topic_id>\n"
            "/groups scan"
        )


async def _list_groups(message: Message):
    """Tampilkan daftar grup target."""
    groups = await get_all_groups()
    
    if not groups:
        await message.reply("Belum ada grup target. Gunakan /groups add atau /groups scan")
        return
    
    text = "**Daftar Grup Target:**\n\n"
    for i, (chat_id, title, is_active, topic_id, topic_name, is_forum, cluster) in enumerate(groups, 1):
        status = "✅" if is_active else "❌"
        display = title or str(chat_id)
        forum_badge = "🧵" if is_forum else ""
        text += f"{i}. {status} {forum_badge} {display} (ID: `{chat_id}`) — Cluster **{cluster}**\n"
        if topic_name:
            text += f"   └─ Topic: {topic_name} (ID: `{topic_id}`)\n"
    
    await message.reply(text)


async def _scan_groups(client: Client, message: Message):
    """Scan semua grup yang user ikuti."""
    status_msg = await message.reply("Scanning grup...")
    
    count = 0
    errors = []
    
    try:
        async for dialog in client.get_dialogs():
            if dialog.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
                try:
                    is_forum = getattr(dialog.chat, "is_forum", False) or False
                    added = await add_group(dialog.chat.id, dialog.chat.title or "", is_forum)
                    if added:
                        count += 1
                except Exception as e:
                    errors.append(str(e))
    except Exception as e:
        errors.append(str(e))
    
    text = f"Scan selesai! Ditambahkan {count} grup.\n"
    if errors:
        text += f"Errors: {len(errors)} (lihat log)"
    
    await status_msg.edit_text(text)


async def _remove_group(message: Message, parts: list[str]):
    """Hapus grup dari target."""
    if len(parts) < 3:
        await message.reply("Gunakan: /groups remove <chat_id> atau /groups remove all")
        return
    
    # Cek apakah confirm DULU (sebelum cek "all")
    if len(parts) > 3 and parts[2].lower() == "all" and parts[3].lower() == "confirm":
        removed = await remove_all_groups()
        await message.reply(
            f"✅ Selesai! **{removed} grup** berhasil dihapus dari target."
        )
        return
    
    # Cek apakah "all" (tanpa confirm)
    if parts[2].lower() == "all":
        all_groups = await get_all_groups()
        if not all_groups:
            await message.reply("Tidak ada grup untuk dihapus.")
            return
        
        total = len(all_groups)
        await message.reply(
            f"⚠️ **PERINGATAN**\n\n"
            f"Anda akan menghapus **{total} grup** dari target.\n\n"
            f"Ketik `/groups remove all confirm` untuk konfirmasi."
        )
        return
    
    # Remove single group
    try:
        chat_id = int(parts[2])
    except ValueError:
        await message.reply("ID grup harus angka atau gunakan 'all'.")
        return
    
    success = await remove_group(chat_id)
    if success:
        await message.reply(f"Grup ID `{chat_id}` dihapus dari target.")
    else:
        await message.reply(f"Grup ID `{chat_id}` tidak ditemukan.")


async def _toggle(message: Message, parts: list[str], active: bool):
    """Aktifkan atau nonaktifkan grup."""
    if len(parts) < 3:
        cmd = "on" if active else "off"
        await message.reply(f"Gunakan: /groups {cmd} <chat_id>")
        return
    
    try:
        chat_id = int(parts[2])
    except ValueError:
        await message.reply("ID grup harus angka.")
        return
    
    success = await toggle_group(chat_id, active)
    status = "diaktifkan" if active else "dinonaktifkan"
    if success:
        await message.reply(f"Grup ID `{chat_id}` {status}.")
    else:
        await message.reply(f"Grup ID `{chat_id}` tidak ditemukan.")


async def _set_topic(client: Client, message: Message, parts: list[str]):
    """Set topic untuk grup target."""
    if len(parts) < 4:
        await message.reply("Gunakan: /groups topic <chat_id> <topic_id>")
        return
    
    try:
        chat_id = int(parts[2])
        topic_id = int(parts[3])
    except ValueError:
        await message.reply("chat_id dan topic_id harus angka.")
        return
    
    if topic_id == 0:
        topic_name = "General"
        topic_id = None
    else:
        topic_name = await topic_title(client, chat_id, topic_id)

    success = await set_topic(chat_id, topic_id, topic_name)
    if success:
        await message.reply(
            f"Topic untuk grup `{chat_id}` diset ke:\n"
            f"**{topic_name}** (ID: `{topic_id}`)"
        )
    else:
        await message.reply(f"Grup `{chat_id}` tidak ditemukan.")


async def _list_topics(client: Client, message: Message, parts: list[str]):
    """Tampilkan daftar topics di grup."""
    if len(parts) < 3:
        await message.reply("Gunakan: /groups topics <chat_id>")
        return
    
    try:
        chat_id = int(parts[2])
    except ValueError:
        await message.reply("chat_id harus angka.")
        return
    
    topics = await fetch_forum_topics(client, chat_id)
    if not topics:
        await message.reply(
            "Tidak ada topic yang bisa dibaca (grup bukan forum atau bot belum jadi member)."
        )
        return
    text = "**Daftar Topics:**\n\n"
    for i, topic in enumerate(topics, 1):
        text += f"{i}. {topic.title} (ID: `{topic.id}`)\n"
    await message.reply(text)


def register_all_handlers(app: Client):
    """Register semua group handlers."""
    register_group_handlers(app)
