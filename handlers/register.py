from pyrogram import Client, filters
from pyrogram.types import Message
from auth import authorize
from database import register_user, unregister_user, get_all_users, set_user_role, is_user_registered, get_user_role

def register_register_handlers(app: Client, owner_id: int):
    
    @app.on_message(filters.command("adduser") & (filters.me | filters.private))
    @authorize(require_admin=True)
    async def cmd_adduser(client: Client, message: Message):
        args = message.command
        if len(args) < 2:
            await message.reply("Gunakan: `/adduser <user_id> [username]`")
            return
            
        try:
            target_id = int(args[1])
        except ValueError:
            await message.reply("❌ User ID harus berupa angka.")
            return
            
        username = args[2] if len(args) > 2 else ""
        
        # Admin hanya bisa menambahkan user, owner bisa menambahkan admin (nanti pakai /setrole)
        success = await register_user(target_id, username, "user", message.from_user.id)
        if success:
            await message.reply(f"✅ User `{target_id}` berhasil ditambahkan dengan role `user`.")
        else:
            await message.reply(f"⚠️ User `{target_id}` sudah terdaftar.")

    @app.on_message(filters.command("deluser") & (filters.me | filters.private))
    @authorize(require_admin=True)
    async def cmd_deluser(client: Client, message: Message):
        args = message.command
        if len(args) < 2:
            await message.reply("Gunakan: `/deluser <user_id>`")
            return
            
        try:
            target_id = int(args[1])
        except ValueError:
            await message.reply("❌ User ID harus berupa angka.")
            return
            
        # Admin tidak boleh menghapus admin/owner
        if message.from_user.id != owner_id:
            target_role = await get_user_role(target_id)
            if target_role == "admin" or target_id == owner_id:
                await message.reply("❌ Admin tidak memiliki izin untuk menghapus user ini.")
                return

        success = await unregister_user(target_id)
        if success:
            await message.reply(f"✅ User `{target_id}` berhasil dihapus.")
        else:
            await message.reply(f"⚠️ User `{target_id}` tidak ditemukan atau sudah dihapus.")

    @app.on_message(filters.command("setrole") & (filters.me | filters.private))
    @authorize(require_owner=True)
    async def cmd_setrole(client: Client, message: Message):
        args = message.command
        if len(args) < 3:
            await message.reply("Gunakan: `/setrole <user_id> <role>`\nRole: `admin`, `user`, `blacklist`")
            return
            
        try:
            target_id = int(args[1])
        except ValueError:
            await message.reply("❌ User ID harus berupa angka.")
            return
            
        role = args[2].lower()
        if role not in ["admin", "user", "blacklist"]:
            await message.reply("❌ Role tidak valid! Pilih: `admin`, `user`, atau `blacklist`.")
            return
            
        if not await is_user_registered(target_id):
            await message.reply(f"⚠️ User `{target_id}` belum terdaftar. Gunakan `/adduser` terlebih dahulu.")
            return

        success = await set_user_role(target_id, role)
        if success:
            await message.reply(f"✅ Role untuk user `{target_id}` berhasil diubah menjadi `{role}`.")
        else:
            await message.reply(f"❌ Gagal mengubah role untuk user `{target_id}`.")

    @app.on_message(filters.command(["users", "listusers"]) & (filters.me | filters.private))
    @authorize(require_admin=True)
    async def cmd_listusers(client: Client, message: Message):
        users = await get_all_users()
        if not users:
            await message.reply("📭 Belum ada user yang terdaftar.")
            return
            
        text = "👥 **Daftar User (RBAC)**\n\n"
        for user_id, username, role, is_active in users:
            status = "✅" if is_active else "❌"
            uname = f"(@{username})" if username else ""
            text += f"- `{user_id}` {uname} | Role: **{role}** | Status: {status}\n"
            
        await message.reply(text)
