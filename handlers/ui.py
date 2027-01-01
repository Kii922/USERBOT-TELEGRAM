import logging
from pyrogram import Client, filters
from pyrogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from auth import check_authorization, OWNER_ID
import auth
from database import (
    get_active_groups,
    get_all_groups,
    get_clusters_summary,
    get_groups_by_cluster,
    set_group_cluster,
    set_topic,
    add_group,
    remove_group,
    toggle_group,
    add_schedule,
    get_all_schedules,
    remove_schedule,
    toggle_schedule,
    register_user,
    unregister_user,
    set_user_role,
    get_all_users,
    is_user_registered,
    get_user_role,
    toggle_user,
    get_recent_logs,
)
from sender import send_to_groups
from days import norm_days, label_days

logger = logging.getLogger(__name__)

# State input teks dari tombol: user_id -> {'action': str, 'msg': Message}
_pending: dict[int, dict] = {}
_topic_names: dict[tuple[int, int], str] = {}
_draft_send: dict[int, str] = {}
PROMO_CLIENT = None  # client userbot (akun asli) untuk kirim/scan/ambil topic


def _promo(client):
    return PROMO_CLIENT or client


def _kb(rows):
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(text, callback_data=data) for text, data in row] for row in rows]
    )


def _is_admin_or_owner(user_id: int) -> bool:
    return user_id == auth.OWNER_ID


async def _allowed(user_id: int) -> bool:
    try:
        return await check_authorization(user_id)
    except Exception:
        return user_id == auth.OWNER_ID


def _menu_text() -> str:
    return (
        "**🤖 Panel Promo Bot**\n\n"
        "Pilih menu di bawah ini (semua bisa lewat tombol, tanpa ngetik command):"
    )


def _menu_kb():
    return _kb([
        [("📤 Kirim Pesan", "ui:send"), ("🗂 Kelola Grup", "ui:groups")],
        [("🧩 Cluster", "ui:clusters"), ("⏰ Jadwal", "ui:schedules")],
        [("👥 User", "ui:users"), ("📊 Status", "ui:status")],
        [("📜 Log Kirim", "ui:logs"), ("❓ Bantuan", "ui:help")],
    ])


def register_ui_handlers(app: Client, promo_client=None):
    global PROMO_CLIENT
    if promo_client is not None:
        PROMO_CLIENT = promo_client
    # ---------------- /menu ----------------
    @app.on_message(filters.command("menu", prefixes="/") & (filters.me | filters.private))
    async def cmd_menu(client: Client, message: Message):
        if not await _allowed(message.from_user.id):
            return await message.reply("❌ Anda belum terdaftar.")
        await message.reply(_menu_text(), reply_markup=_menu_kb())

    @app.on_message(filters.command("start", prefixes="/") & filters.private)
    async def cmd_start_ui(client: Client, message: Message):
        if not await _allowed(message.from_user.id if message.from_user else message.chat.id):
            return await message.reply("❌ Anda belum terdaftar. Minta owner menambahkan ID kamu.")
        await message.reply(_menu_text(), reply_markup=_menu_kb())

    @app.on_message(filters.command("help", prefixes="/") & filters.private)
    async def cmd_help_ui(client: Client, message: Message):
        if not await _allowed(message.from_user.id if message.from_user else message.chat.id):
            return await message.reply("❌ Anda belum terdaftar.")
        from handlers.help import HELP_TEXT
        await message.reply(HELP_TEXT[:4000], reply_markup=_kb([[("🔙 Menu Utama", "ui:menu")]]))

    # ---------------- terima input teks dari tombol ----------------
    @app.on_message((filters.me | filters.private) & filters.text)
    async def ui_text_input(client: Client, message: Message):
        text = (message.text or "").strip()
        if text.startswith("/"):
            return
        uid = message.from_user.id if message.from_user else message.chat.id
        st = _pending.get(uid)
        if not st:
            return
        _pending.pop(uid, None)
        action, src = st["action"], st["msg"]
        try:
            if action == "send":
                _draft_send[uid] = text
                preview = text if len(text) <= 3500 else text[:3500] + "\n...(dipotong)"
                await src.edit_text(
                    "**👁 Preview Pesan**\n\n" + preview + "\n\n— Kirim ke semua grup target?",
                    reply_markup=_kb([[("✅ Kirim Sekarang", "ui:send_go"), ("✏️ Ubah", "ui:send")],
                                      [("🔙 Menu Utama", "ui:menu")]]),
                )

            elif action == "group_add":
                parts = text.split()
                chat_id = int(parts[0])
                topic_id = int(parts[1]) if len(parts) > 1 else None
                cluster = int(parts[2]) if len(parts) > 2 else 1
                title = ""
                try:
                    chat = await _promo(client).get_chat(chat_id)
                    title = chat.title or ""
                except Exception:
                    pass
                await add_group(chat_id, title, False)
                if topic_id is not None:
                    from database import set_topic
                    await set_topic(chat_id, topic_id, f"Topic #{topic_id}")
                if cluster != 1:
                    await set_group_cluster(chat_id, cluster)
                await src.edit_text(
                    f"✅ Grup `{chat_id}` ditambahkan (Cluster {cluster}).",
                    reply_markup=_kb([[("🔙 Kelola Grup", "ui:groups")]]),
                )

            elif action == "cluster_set":
                parts = text.split()
                chat_id, cluster = int(parts[0]), int(parts[1])
                ok = await set_group_cluster(chat_id, cluster)
                msg = f"✅ Grup `{chat_id}` → Cluster {cluster}." if ok else f"❌ Grup `{chat_id}` tidak ditemukan."
                await src.edit_text(msg, reply_markup=_kb([[("🔙 Cluster", "ui:clusters")]]))

            elif action == "sched_add":
                # format: [cluster] [hari] <HH:MM> <pesan>
                toks = text.split()
                ti = next((i for i, t in enumerate(toks) if ":" in t and t.split(":")[0].isdigit()), None)
                if ti is None or ti + 1 >= len(toks):
                    await src.edit_text(
                        "Format: `[cluster] [hari] <HH:MM> <pesan>`\nContoh: `1 10:00 Promo` atau `1 senin,kamis 10:00 Promo`",
                        reply_markup=_kb([[("🔙 Jadwal", "ui:schedules")]]),
                    )
                    return
                cluster, days = 1, "all"
                for t in toks[:ti]:
                    if t.isdigit() and cluster == 1:
                        cluster = int(t)
                    else:
                        days = norm_days(t)
                time_raw = toks[ti]
                msg_text = " ".join(toks[ti + 1:]).strip()
                hh, mm = map(int, time_raw.split(":"))
                if not (0 <= hh < 24 and 0 <= mm < 60):
                    raise ValueError("jam")
                stime = f"{hh:02d}:{mm:02d}"
                sid = await add_schedule(msg_text, stime, cluster, days)
                await src.edit_text(
                    f"✅ Jadwal ditambahkan\nID: `{sid}` | Cluster **{cluster}** | Jam **{stime}** | Hari **{label_days(days)}**\nPesan: `{msg_text}`",
                    reply_markup=_kb([[("🔙 Jadwal", "ui:schedules")]]),
                )

            elif action == "user_add":
                parts = text.split(maxsplit=1)
                target = int(parts[0])
                username = parts[1].strip().lstrip("@") if len(parts) > 1 else ""
                ok = await register_user(target, username, "user", uid)
                msg = f"✅ User `{target}` ditambahkan." if ok else f"⚠️ User `{target}` sudah terdaftar."
                await src.edit_text(msg, reply_markup=_kb([[("🔙 User", "ui:users")]]))

            elif action == "user_del":
                target = int(text.split()[0])
                ok = await unregister_user(target)
                msg = f"✅ User `{target}` dihapus." if ok else f"⚠️ User `{target}` tidak ditemukan."
                await src.edit_text(msg, reply_markup=_kb([[("🔙 User", "ui:users")]]))

            elif action == "user_role":
                parts = text.split()
                target, role = int(parts[0]), parts[1].lower()
                if role not in ("admin", "user", "blacklist"):
                    await src.edit_text("Role harus: admin / user / blacklist",
                                        reply_markup=_kb([[("🔙 User", "ui:users")]]))
                    return
                ok = await set_user_role(target, role)
                msg = f"✅ Role `{target}` → `{role}`." if ok else f"⚠️ User `{target}` belum terdaftar."
                await src.edit_text(msg, reply_markup=_kb([[("🔙 User", "ui:users")]]))

        except Exception as e:
            logger.error(f"UI input {action} error: {e}")
            try:
                await src.edit_text(
                    f"❌ Gagal: {e}",
                    reply_markup=_kb([[("🔙 Menu Utama", "ui:menu")]]),
                )
            except Exception:
                pass

    # ---------------- tombol callback ----------------
    @app.on_callback_query(filters.regex(r"^ui:"))
    async def ui_callback(client: Client, cq: CallbackQuery):
        data = cq.data
        uid = cq.from_user.id if cq.from_user else cq.message.chat.id

        if not await _allowed(uid):
            return await cq.answer("Anda belum terdaftar", show_alert=True)

        try:
            await cq.answer()
        except Exception:
            pass

        if data == "ui:menu":
            _pending.pop(uid, None)
            return await cq.message.edit_text(_menu_text(), reply_markup=_menu_kb())

        if data == "ui:help":
            from handlers.help import HELP_TEXT
            return await cq.message.edit_text(
                HELP_TEXT[:4000], reply_markup=_kb([[("🔙 Menu Utama", "ui:menu")]])
            )

        if data == "ui:status":
            all_groups = await get_all_groups()
            active = await get_active_groups()
            users = await get_all_users()
            ring = await get_clusters_summary()
            cluster_txt = ", ".join(f"C{c}: {a}/{t} grup" for c, t, a in ring) or "-"
            return await cq.message.edit_text(
                "**📊 Status Bot**\n\n"
                f"**Grup Target:** {len(active)} aktif / {len(all_groups)} total\n"
                f"**Cluster:** {cluster_txt}\n"
                f"**User Terdaftar:** {len(users)}\n\n"
                "Bot berjalan normal ✅",
                reply_markup=_kb([[("🔄 Refresh", "ui:status")], [("🔙 Menu Utama", "ui:menu")]]),
            )

        # ---------- Kirim Pesan ----------
        if data == "ui:send":
            _pending[uid] = {"action": "send", "msg": cq.message}
            return await cq.message.edit_text(
                "**📤 Kirim Pesan Promosi**\n\n"
                "Kirim pesan yang mau dipromosikan sekarang (langsung ketik di chat ini).\n"
                "Teks itu akan dikirim ke SEMUA grup aktif (semua cluster).\n\n"
                "Ketik /batal untuk membatalkan.",
                reply_markup=_kb([[("🔙 Menu Utama", "ui:menu")]]),
            )

        # ---------- Kelola Grup ----------
        if data == "ui:groups":
            groups = await get_all_groups()
            aktif = sum(1 for g in groups if g[2])
            return await cq.message.edit_text(
                f"**🗂 Kelola Grup**\n\nTotal: {len(groups)} grup | Aktif: {aktif}",
                reply_markup=_kb([
                    [("📋 Daftar Grup", "ui:groups_list"), ("🔎 Scan Grup", "ui:groups_scan")],
                    [("➕ Tambah Grup", "ui:groups_add"), ("🧵 Set Topic", "ui:topic_groups")],
                    [("🔙 Menu Utama", "ui:menu")],
                ]),
            )

        if data == "ui:groups_list":
            groups = await get_all_groups()
            if not groups:
                txt = "Belum ada grup target."
            else:
                txt = "**Daftar Grup Target:**\n\n"
                for i, (cid, title, is_active, topic_id, topic_name, is_forum, cluster) in enumerate(groups, 1):
                    txt += (
                        f"{i}. {'✅' if is_active else '❌'} {title or cid} "
                        f"(ID: `{cid}`) — Cluster **{cluster}**\n"
                    )
                    if topic_name:
                        txt += f"   └─ {topic_name}\n"
                txt = txt[:4000]
            rows = [[("🗑 Hapus Semua Grup", "ui:gremoveall")], [("🔙 Kelola Grup", "ui:groups")]]
            # tombol toggle + hapus untuk 6 grup pertama
            for g in groups[:6]:
                cid, title, is_active = g[0], g[1], g[2]
                rows.append([
                    (f"{'⏸ Nonaktif' if is_active else '▶️ Aktif'} {title or cid}",
                     f"ui:gtoggle:{cid}:{0 if is_active else 1}"),
                    (f"🗑 Hapus", f"ui:gdel:{cid}"),
                ])
            return await cq.message.edit_text(txt, reply_markup=_kb(rows))

        if data.startswith("ui:gtoggle:"):
            _, _, cid, val = data.split(":")
            await toggle_group(int(cid), int(val))
            data = "ui:groups_list"
            groups = await get_all_groups()
            txt = "**Daftar Grup Target:**\n\n"
            for i, (c, title, is_active, topic_id, topic_name, is_forum, cluster) in enumerate(groups, 1):
                txt += f"{i}. {'✅' if is_active else '❌'} {title or c} (ID: `{c}`) — Cluster **{cluster}**\n"
            rows = [[("🗑 Hapus Semua Grup", "ui:gremoveall")], [("🔙 Kelola Grup", "ui:groups")]]
            for g in groups[:6]:
                c, title, is_active = g[0], g[1], g[2]
                rows.append([
                    (f"{'⏸ Nonaktif' if is_active else '▶️ Aktif'} {title or c}",
                     f"ui:gtoggle:{c}:{0 if is_active else 1}"),
                    ("🗑 Hapus", f"ui:gdel:{c}"),
                ])
            return await cq.message.edit_text(txt[:4000], reply_markup=_kb(rows))

        if data == "ui:groups_scan":
            await cq.message.edit_text("🔎 Scanning grup...")
            from pyrogram.enums import ChatType
            added, updated = 0, 0
            async for dialog in _promo(client).get_dialogs():
                if dialog.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
                    try:
                        is_forum = getattr(dialog.chat, "is_forum", False) or False
                        ok = await add_group(dialog.chat.id, dialog.chat.title or "", is_forum)
                        if ok:
                            added += 1
                        else:
                            updated += 1
                    except Exception:
                        pass
            return await cq.message.edit_text(
                f"✅ Scan selesai!\n\nGrup baru: **{added}**\nSudah ada (diperbarui): **{updated}**",
                reply_markup=_kb([[("🔙 Kelola Grup", "ui:groups")], [("🔙 Menu Utama", "ui:menu")]]),
            )

        if data == "ui:groups_add":
            _pending[uid] = {"action": "group_add", "msg": cq.message}
            return await cq.message.edit_text(
                "**➕ Tambah Grup**\n\n"
                "Kirim dengan format:\n"
                "`chat_id`\n"
                "`chat_id topic_id`\n"
                "`chat_id topic_id cluster`\n\n"
                "Contoh: `-1001234567890` atau `-1001234567890 25 2`",
                reply_markup=_kb([[("🔙 Kelola Grup", "ui:groups")]]),
            )

        # ---------- Set Topic (pilih grup -> pilih topic, tanpa ketik ID) ----------
        if data == "ui:topic_groups":
            from handlers.groups import fetch_forum_topics
            groups = await get_all_groups()
            if not groups:
                return await cq.message.edit_text(
                    "Belum ada grup target. Tambahkan grup dulu (Scan/Tambah Grup).",
                    reply_markup=_kb([[("🔙 Kelola Grup", "ui:groups")]]),
                )
            # tampilkan maksimal 20 grup
            rows = [[(f"🧵 {title or cid} — {cluster}", f"ui:topic_pick:{cid}")
                     for cid, title, _a, _t, _tn, _f, cluster in [groups[i]]] for i in range(min(len(groups), 20))]
            rows.append([("🔙 Kelola Grup", "ui:groups")])
            return await cq.message.edit_text(
                "**🧵 Set Topic**\n\nPilih grup dulu, lalu pilih topic dari daftar (tinggal tap, nggak perlu ketik ID).",
                reply_markup=_kb(rows),
            )

        if data.startswith("ui:topic_pick:"):
            from handlers.groups import fetch_forum_topics
            cid = int(data.split(":")[2])
            await cq.message.edit_text("⏳ Mengambil daftar topic...")
            topics = await fetch_forum_topics(_promo(client), cid)
            if not topics:
                return await cq.message.edit_text(
                    f"Grup `{cid}` bukan forum / tidak ada topic yang bisa dibaca.\n"
                    "Pastikan akun userbot sudah join & jadi member grup.",
                    reply_markup=_kb([[("🔙 Set Topic", "ui:topic_groups")]]),
                )
            rows = []
            for t in topics[:30]:
                _topic_names[(cid, t.id)] = t.title or f"Topic #{t.id}"
                rows.append([(f"📌 {t.title or t.id}", f"ui:topic_set:{cid}:{t.id}")])
            rows.append([(("📍 General"), f"ui:topic_set:{cid}:0")])
            rows.append([("🔙 Set Topic", "ui:topic_groups")])
            return await cq.message.edit_text(
                f"**🧵 Pilih Topic**\nGrup ID: `{cid}`\n\nTap salah satu topic untuk dijadikan target kirim.",
                reply_markup=_kb(rows),
            )

        if data.startswith("ui:topic_set:"):
            _, _, cid_s, tid_s = data.split(":")
            cid, tid = int(cid_s), int(tid_s)
            if tid == 0:
                ok = await set_topic(cid, None, "")
                tname = "General"
            else:
                tname = _topic_names.get((cid, tid))
                if not tname:
                    from handlers.groups import topic_title
                    tname = await topic_title(_promo(client), cid, tid)
                ok = await set_topic(cid, tid, tname)
            msg = (f"✅ Topic target disimpan!\n\nGrup: `{cid}`\nTopic: **{tname}**"
                   if ok else f"❌ Grup `{cid}` belum ada di daftar target.")
            return await cq.message.edit_text(
                msg,
                reply_markup=_kb([[("🧵 Pilih Topic Lain", f"ui:topic_pick:{cid}")],
                                  [("🔙 Kelola Grup", "ui:groups")], [("🔙 Menu Utama", "ui:menu")]]),
            )

        # ---------- Log kirim ----------
        if data == "ui:logs":
            logs = await get_recent_logs(10)
            if not logs:
                txt = "Belum ada log pengiriman."
            else:
                txt = "**📜 10 Log Kirim Terakhir:**\n\n"
                for cid, status, err, sent_at in logs:
                    icon = "✅" if status == "success" else "❌"
                    line = f"{icon} `{cid}` — {status} ({sent_at})\n"
                    if err and status != "success":
                        line += f"   └─ {err[:80]}\n"
                    txt += line
            return await cq.message.edit_text(
                txt[:4000],
                reply_markup=_kb([[("🔄 Refresh", "ui:logs")], [("🔙 Menu Utama", "ui:menu")]]),
            )

        # ---------- Kirim dari preview ----------
        if data == "ui:send_go":
            draft = _draft_send.pop(uid, None)
            if not draft:
                return await cq.answer("Draft kosong, kirim ulang teksnya", show_alert=True)
            await cq.message.edit_text("📤 Mengirim ke semua grup target...")
            result = await send_to_groups(_promo(client), draft)
            summary = result.summary()
            if len(summary) > 3900:
                summary = summary[:3900] + "\n... (dipotong)"
            return await cq.message.edit_text(
                summary, reply_markup=_kb([[("🔙 Menu Utama", "ui:menu")]])
            )

        if data.startswith("ui:gdel:"):
            cid = int(data.split(":")[2])
            await remove_group(cid)
            groups = await get_all_groups()
            rows = [[("🔙 Kelola Grup", "ui:groups")]]
            txt = "**Daftar Grup Target:**\n\n"
            for i, g in enumerate(groups, 1):
                txt += f"{i}. {'✅' if g[2] else '❌'} {g[1] or g[0]} (ID: `{g[0]}`) — Cluster **{g[6]}**\n"
            await cq.answer(f"Grup {cid} dihapus")
            return await cq.message.edit_text(
                txt[:4000] if groups else "Belum ada grup target.",
                reply_markup=_kb(rows),
            )

        if data == "ui:gremoveall":
            return await cq.message.edit_text(
                "⚠️ Hapus SEMUA grup target?",
                reply_markup=_kb([[("✅ Ya, Hapus Semua", "ui:gremoveall_yes")],
                                  [("🔙 Kelola Grup", "ui:groups")]]),
            )

        if data == "ui:gremoveall_yes":
            from database import remove_all_groups
            n = await remove_all_groups()
            await cq.answer(f"{n} grup dihapus")
            return await cq.message.edit_text(
                f"✅ Semua grup dihapus ({n} grup).",
                reply_markup=_kb([[("🔙 Kelola Grup", "ui:groups")], [("🔙 Menu Utama", "ui:menu")]]),
            )

        if data.startswith("ui:utoggle:"):
            _, _, uid_s, val = data.split(":")
            await toggle_user(int(uid_s), int(val))
            await cq.answer("Status user diupdate")
            users = await get_all_users()
            txt = "👥 **Daftar User:**\n\n" if users else "Belum ada user terdaftar."
            rows = [[("🔙 User", "ui:users")]]
            for u in users[:8]:
                txt += f"• `{u[0]}` (@{u[1] or '-'}) | {u[2]} | {'✅' if u[3] else '❌'}\n"
                rows.insert(0, [(f"{'⏸ Nonaktifkan' if u[3] else '▶️ Aktifkan'} {u[0]}", f"ui:utoggle:{u[0]}:{0 if u[3] else 1}")])
            return await cq.message.edit_text(txt[:4000], reply_markup=_kb(rows))

        # ---------- Cluster ----------
        if data == "ui:clusters":
            ring = await get_clusters_summary()
            if not ring:
                txt = "Belum ada grup. Tambahkan grup dulu."
                rows = [[("🔙 Menu Utama", "ui:menu")]]
            else:
                txt = "**🧩 Cluster Promosi**\n\n"
                rows = []
                for cluster, total, aktif in ring:
                    txt += f"• Cluster **{cluster}** — {aktif}/{total} grup aktif\n"
                    rows.append([(f"📋 Lihat Cluster {cluster}", f"ui:cluster:{cluster}")])
                rows.append([("✏️ Pindah Grup ke Cluster", "ui:cluster_set")])
                rows.append([("🔙 Menu Utama", "ui:menu")])
            return await cq.message.edit_text(txt, reply_markup=_kb(rows))

        if data.startswith("ui:cluster:"):
            cluster = int(data.split(":")[2])
            rows = await get_groups_by_cluster(cluster)
            if not rows:
                txt = f"Cluster **{cluster}** belum ada grup."
            else:
                txt = f"**Cluster {cluster}** ({len(rows)} grup):\n\n"
                for i, (cid, title, is_active, topic_id, topic_name) in enumerate(rows, 1):
                    txt += f"{i}. {'✅' if is_active else '❌'} {title or cid} (ID: `{cid}`)\n"
            return await cq.message.edit_text(
                txt[:4000],
                reply_markup=_kb([[("🔙 Cluster", "ui:clusters")], [("🔙 Menu Utama", "ui:menu")]]),
            )

        if data == "ui:cluster_set":
            _pending[uid] = {"action": "cluster_set", "msg": cq.message}
            return await cq.message.edit_text(
                "**✏️ Pindah Grup ke Cluster**\n\n"
                "Kirim: `<chat_id> <no_cluster>`\n"
                "Contoh: `-1001234567890 2`",
                reply_markup=_kb([[("🔙 Cluster", "ui:clusters")]]),
            )

        # ---------- Jadwal ----------
        if data == "ui:schedules":
            schedules = await get_all_schedules()
            rows = [[("➕ Tambah Jadwal", "ui:sched_add")]]
            if not schedules:
                txt = "**⏰ Jadwal Pesan**\n\nBelum ada jadwal."
            else:
                txt = "**⏰ Daftar Jadwal Pesan**\n\n"
                for i, (sid, mtext, stime, is_active, cluster, days) in enumerate(schedules, 1):
                    preview = mtext[:40] + ("..." if len(mtext) > 40 else "")
                    txt += f"{i}. {'✅' if is_active else '❌'} **{stime}** (Cluster {cluster} · {label_days(days)}) — `{preview}`\n"
                    rows.append([
                        (f"{'⏸ Off' if is_active else '▶️ On'} #{i}", f"ui:sched_toggle:{sid}:{0 if is_active else 1}"),
                        (f"🧪 Test #{i}", f"ui:sched_test:{sid}"),
                        (f"🗑 Hapus #{i}", f"ui:sched_del:{sid}"),
                    ])
            rows.append([("🔙 Menu Utama", "ui:menu")])
            return await cq.message.edit_text(txt[:4000], reply_markup=_kb(rows))

        if data == "ui:sched_add":
            _pending[uid] = {"action": "sched_add", "msg": cq.message}
            return await cq.message.edit_text(
                "**➕ Tambah Jadwal**\n\n"
                "Format: `[cluster] [hari] <HH:MM> <pesan>`\n"
                "Contoh: `1 10:00 Promo pagi` (setiap hari)\n"
                "Contoh: `2 05:00 Promo subuh`\n"
                "Contoh: `1 senin,rabu,jumat 10:00 Promo` (hari tertentu)\n"
                "Hari: senin selasa rabu kamis jumat sabtu minggu (atau 1-7, atau `setiap`)",
                reply_markup=_kb([[("🔙 Jadwal", "ui:schedules")]]),
            )

        if data.startswith("ui:sched_toggle:"):
            _, _, sid, val = data.split(":")
            await toggle_schedule(int(sid), bool(int(val)))
            # render ulang daftar
            schedules = await get_all_schedules()
            rows = [[("➕ Tambah Jadwal", "ui:sched_add")]]
            txt = "**⏰ Daftar Jadwal Pesan**\n\n"
            for i, (s_id, mtext, stime, is_active, cluster, days) in enumerate(schedules, 1):
                preview = mtext[:40] + ("..." if len(mtext) > 40 else "")
                txt += f"{i}. {'✅' if is_active else '❌'} **{stime}** (Cluster {cluster} · {label_days(days)}) — `{preview}`\n"
                rows.append([
                    (f"{'⏸ Off' if is_active else '▶️ On'} #{i}", f"ui:sched_toggle:{s_id}:{0 if is_active else 1}"),
                    (f"🧪 Test #{i}", f"ui:sched_test:{s_id}"),
                    (f"🗑 Hapus #{i}", f"ui:sched_del:{s_id}"),
                ])
            rows.append([("🔙 Menu Utama", "ui:menu")])
            return await cq.message.edit_text(txt[:4000], reply_markup=_kb(rows))

        if data.startswith("ui:sched_del:"):
            sid = int(data.split(":")[2])
            await remove_schedule(sid)
            schedules = await get_all_schedules()
            rows = [[("➕ Tambah Jadwal", "ui:sched_add")]]
            txt = "**⏰ Daftar Jadwal Pesan**\n\n" if schedules else "**⏰ Jadwal Pesan**\n\nBelum ada jadwal."
            for i, (s_id, mtext, stime, is_active, cluster, days) in enumerate(schedules, 1):
                preview = mtext[:40] + ("..." if len(mtext) > 40 else "")
                txt += f"{i}. {'✅' if is_active else '❌'} **{stime}** (Cluster {cluster} · {label_days(days)}) — `{preview}`\n"
                rows.append([
                    (f"{'⏸ Off' if is_active else '▶️ On'} #{i}", f"ui:sched_toggle:{s_id}:{0 if is_active else 1}"),
                    (f"🧪 Test #{i}", f"ui:sched_test:{s_id}"),
                    (f"🗑 Hapus #{i}", f"ui:sched_del:{s_id}"),
                ])
            rows.append([("🔙 Menu Utama", "ui:menu")])
            return await cq.message.edit_text(txt[:4000], reply_markup=_kb(rows))

        if data.startswith("ui:sched_test:"):
            sid = int(data.split(":")[2])
            schedules = await get_all_schedules()
            target = next((x for x in schedules if x[0] == sid), None)
            if not target:
                return await cq.answer("Jadwal tidak ditemukan", show_alert=True)
            _, mtext, stime, is_active, cluster, days = target
            await cq.message.edit_text(f"🧪 Testing jadwal **{stime}** (Cluster {cluster})...")
            result = await send_to_groups(_promo(client), mtext, cluster=cluster)
            return await cq.message.edit_text(
                f"✅ Test selesai!\n\nJam: **{stime}** | Cluster **{cluster}**\n"
                f"Terkirim: **{len(result.success)}/{result.total}**",
                reply_markup=_kb([[("🔙 Jadwal", "ui:schedules")], [("🔙 Menu Utama", "ui:menu")]]),
            )

        # ---------- User ----------
        if data == "ui:users":
            users = await get_all_users()
            rows = [
                [("📋 Daftar User", "ui:users_list"), ("➕ Tambah User", "ui:users_add")],
                [("🗑 Hapus User", "ui:users_del"), ("🎭 Ubah Role", "ui:users_role")],
                [("⏯ Aktif/Nonaktif User", "ui:users_toggle")],
                [("🔙 Menu Utama", "ui:menu")],
            ]
            return await cq.message.edit_text(
                f"**👥 Manajemen User (RBAC)**\n\nTotal user terdaftar: {len(users)}",
                reply_markup=_kb(rows),
            )

        if data == "ui:users_list":
            users = await get_all_users()
            txt = "👥 **Daftar User:**\n\n" if users else "Belum ada user terdaftar."
            for uid_, username, role, is_active in users:
                txt += f"• `{uid_}` (@{username or '-'}) | {role} | {'✅' if is_active else '❌'}\n"
            return await cq.message.edit_text(
                txt[:4000], reply_markup=_kb([[("🔙 User", "ui:users")]])
            )

        if data == "ui:users_toggle":
            users = await get_all_users()
            if not users:
                return await cq.message.edit_text("Belum ada user.", reply_markup=_kb([[("🔙 User", "ui:users")]]))
            rows = []
            for u in users[:8]:
                rows.append([(f"{'⏸ Nonaktifkan' if u[3] else '▶️ Aktifkan'} {u[0]} (@{u[1] or '-'})",
                              f"ui:utoggle:{u[0]}:{0 if u[3] else 1}")])
            rows.append([("🔙 User", "ui:users")])
            return await cq.message.edit_text(
                "**⏯ Aktif / Nonaktif User**\nTap untuk ubah:", reply_markup=_kb(rows)
            )

        if data == "ui:users_add":
            _pending[uid] = {"action": "user_add", "msg": cq.message}
            return await cq.message.edit_text(
                "**➕ Tambah User**\n\nKirim: `<user_id> [username]`\nContoh: `123456789 budi`",
                reply_markup=_kb([[("🔙 User", "ui:users")]]),
            )

        if data == "ui:users_del":
            _pending[uid] = {"action": "user_del", "msg": cq.message}
            return await cq.message.edit_text(
                "**🗑 Hapus User**\n\nKirim: `<user_id>`",
                reply_markup=_kb([[("🔙 User", "ui:users")]]),
            )

        if data == "ui:users_role":
            _pending[uid] = {"action": "user_role", "msg": cq.message}
            return await cq.message.edit_text(
                "**🎭 Ubah Role**\n\nKirim: `<user_id> <admin|user|blacklist>`",
                reply_markup=_kb([[("🔙 User", "ui:users")]]),
            )

    # ---------------- /batal ----------------
    @app.on_message(filters.command("batal", prefixes="/") & (filters.me | filters.private))
    async def cmd_batal(client: Client, message: Message):
        uid = message.from_user.id if message.from_user else message.chat.id
        if _pending.pop(uid, None):
            await message.reply("❌ Dibatalkan. Ketik /menu untuk buka panel lagi.")
        else:
            await message.reply("Tidak ada aksi yang sedang berjalan.")
