import time
import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional, Dict, Any, Set, Tuple, List

import discord

import database

logger = logging.getLogger("VoiceLogger")


def format_voice_duration(seconds: int) -> str:
    """Format detik menjadi durasi lengkap yang mudah dibaca (contoh: '1 jam 12 menit 30 detik')."""
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)

    parts: List[str] = []
    if days > 0:
        parts.append(f"{days} hari")
    if hours > 0:
        parts.append(f"{hours} jam")
    if minutes > 0:
        parts.append(f"{minutes} menit")
    if secs > 0 or not parts:
        parts.append(f"{secs} detik")
    return " ".join(parts)


def format_hms(seconds: int) -> str:
    """Format detik ke HH:MM:SS."""
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def is_admin_only_channel(guild: discord.Guild, channel: discord.abc.GuildChannel) -> bool:
    """Cek apakah channel log tidak dapat dilihat oleh @everyone."""
    if not guild or not channel:
        return False
    everyone_perms = channel.permissions_for(guild.default_role)
    return not everyone_perms.view_channel


async def lock_channel_for_admin_only(
    guild: discord.Guild,
    channel: discord.TextChannel,
    actor: Optional[discord.abc.User] = None,
):
    """Kunci izin channel agar hanya Admin & Bot yang dapat melihat dan membaca log."""
    await channel.set_permissions(
        guild.default_role,
        view_channel=False,
        send_messages=False,
        read_message_history=False,
        reason="Kunci channel log voice khusus Admin",
    )
    if guild.me:
        await channel.set_permissions(
            guild.me,
            view_channel=True,
            send_messages=True,
            embed_links=True,
            read_message_history=True,
            reason="Izin bot untuk mengirim log voice admin",
        )
    if isinstance(actor, discord.Member) and not actor.guild_permissions.administrator:
        await channel.set_permissions(
            actor,
            view_channel=True,
            read_message_history=True,
            reason="Akses pengelola server ke channel log voice",
        )


async def create_admin_only_log_channel(
    guild: discord.Guild,
    actor: Optional[discord.abc.User] = None,
    name: str = "🔒log-voice-admin",
) -> discord.TextChannel:
    """Buat channel teks privat baru yang hanya bisa diakses Admin & Bot."""
    overwrites: Dict[Any, discord.PermissionOverwrite] = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=False,
            send_messages=False,
            read_message_history=False,
        )
    }
    if guild.me:
        overwrites[guild.me] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            embed_links=True,
            read_message_history=True,
        )
    if isinstance(actor, discord.Member) and not actor.guild_permissions.administrator:
        overwrites[actor] = discord.PermissionOverwrite(
            view_channel=True,
            read_message_history=True,
        )

    return await guild.create_text_channel(
        name=name,
        overwrites=overwrites,
        topic="🔐 Log otomatis durasi & aktivitas naik/turun Voice Channel (Khusus Admin).",
        reason="Membuat channel log durasi voice khusus Admin",
    )


class VoiceChannelLogger:
    """Pencatat durasi member naik/turun pada Voice Channel tertentu ke chat privat Admin."""

    def __init__(self, brand_name: str = "by pallpalee"):
        self.brand_name = brand_name
        self.configs: Dict[int, Dict[str, Any]] = {}
        self.watched_channels: Dict[int, Set[int]] = {}
        self.active_sessions: Dict[Tuple[int, int, int], float] = {}
        self._live_locks: Dict[int, asyncio.Lock] = {}
        self._last_live_edit_ts: Dict[int, float] = {}
        self._last_live_was_empty: Dict[int, bool] = {}

    async def load(self):
        """Muat konfigurasi, target channel, dan sesi aktif dari SQLite."""
        self.configs = await database.get_all_voice_log_configs()
        self.watched_channels = await database.get_all_voice_log_targets()
        self.active_sessions = await database.get_all_voice_active_sessions()
        if self.configs:
            logger.info(
                f"🎙️ Memuat {len(self.configs)} konfigurasi log durasi voice "
                f"({len(self.active_sessions)} sesi aktif) dari SQLite."
            )

    def get_config(self, guild_id: int) -> Optional[Dict[str, Any]]:
        """Ambil konfigurasi voice log aktif untuk guild."""
        return self.configs.get(guild_id)

    def get_watched_channels(self, guild_id: int) -> Set[int]:
        """Ambil set ID voice channel yang dipantau pada guild."""
        return set(self.watched_channels.get(guild_id, set()))

    def is_channel_watched(
        self,
        guild: discord.Guild,
        channel: Optional[discord.abc.GuildChannel],
    ) -> bool:
        """Cek apakah voice/stage channel termasuk yang dipantau pada guild."""
        if not guild or not channel:
            return False
        cfg = self.configs.get(guild.id)
        if not cfg:
            return False
        if cfg.get("watch_all"):
            if guild.afk_channel and channel.id == guild.afk_channel.id:
                return False
            return True
        return channel.id in self.watched_channels.get(guild.id, set())

    async def set_config(
        self,
        guild_id: int,
        log_channel_id: int,
        log_joins: bool = True,
        ignore_bots: bool = True,
        watch_all: bool = False,
        live_panel: bool = True,
    ):
        """Simpan atau perbarui pengaturan log durasi voice untuk guild."""
        prev = self.configs.get(guild_id)
        prev_msg_id = (
            prev.get("live_message_id")
            if prev and prev.get("log_channel_id") == log_channel_id
            else None
        )
        await database.set_voice_log_config(
            guild_id=guild_id,
            log_channel_id=log_channel_id,
            log_joins=log_joins,
            ignore_bots=ignore_bots,
            watch_all=watch_all,
            live_panel=live_panel,
        )
        self.configs[guild_id] = {
            "guild_id": guild_id,
            "log_channel_id": log_channel_id,
            "log_joins": log_joins,
            "ignore_bots": ignore_bots,
            "watch_all": watch_all,
            "live_panel": live_panel,
            "live_message_id": prev_msg_id,
        }
        self._last_live_was_empty.pop(guild_id, None)

    async def set_live_panel_enabled(self, guild_id: int, enabled: bool):
        """Aktifkan atau nonaktifkan Live Monitor panel untuk guild."""
        await database.set_voice_log_live_panel(guild_id, enabled)
        if guild_id in self.configs:
            self.configs[guild_id]["live_panel"] = enabled
            self._last_live_was_empty.pop(guild_id, None)

    def get_guild_active_count(self, guild_id: int) -> int:
        """Hitung jumlah sesi voice aktif pada guild."""
        return sum(1 for (gid, _, _) in self.active_sessions if gid == guild_id)

    async def disable_config(self, guild_id: int) -> bool:
        """Nonaktifkan log durasi voice untuk guild."""
        self.configs.pop(guild_id, None)
        self._last_live_edit_ts.pop(guild_id, None)
        self._last_live_was_empty.pop(guild_id, None)
        for key in [k for k in self.active_sessions if k[0] == guild_id]:
            self.active_sessions.pop(key, None)
        return await database.disable_voice_log(guild_id)

    async def add_watch_channel(self, guild_id: int, voice_channel_id: int):
        """Tambahkan voice channel ke daftar pemantauan."""
        await database.add_voice_log_target(guild_id, voice_channel_id)
        self.watched_channels.setdefault(guild_id, set()).add(voice_channel_id)

    async def remove_watch_channel(self, guild_id: int, voice_channel_id: int) -> bool:
        """Hapus voice channel dari daftar pemantauan."""
        removed = await database.remove_voice_log_target(guild_id, voice_channel_id)
        if guild_id in self.watched_channels:
            self.watched_channels[guild_id].discard(voice_channel_id)
        for key in [
            k for k in self.active_sessions if k[0] == guild_id and k[1] == voice_channel_id
        ]:
            self.active_sessions.pop(key, None)
        return removed

    async def seed_channel_members(
        self, guild: discord.Guild, channel: discord.abc.GuildChannel
    ) -> int:
        """Mulai catat member yang sudah berada di voice channel saat pemantauan baru diaktifkan."""
        cfg = self.configs.get(guild.id)
        if not cfg or not hasattr(channel, "members"):
            return 0
        now = time.time()
        started = 0
        for m in channel.members:
            if cfg.get("ignore_bots", True) and m.bot:
                continue
            key = (guild.id, channel.id, m.id)
            if key not in self.active_sessions:
                self.active_sessions[key] = now
                await database.upsert_voice_active_session(guild.id, channel.id, m.id, now)
                started += 1
        return started

    async def sync_on_ready(self, bot: discord.Client):
        """Sinkronkan sesi aktif di SQLite dengan kondisi member di voice saat bot online/restart."""
        now = time.time()
        present_keys: Set[Tuple[int, int, int]] = set()

        for guild in bot.guilds:
            cfg = self.configs.get(guild.id)
            if not cfg:
                continue

            channels = list(guild.voice_channels) + list(guild.stage_channels)
            for ch in channels:
                if not self.is_channel_watched(guild, ch):
                    continue
                for member in ch.members:
                    if cfg.get("ignore_bots", True) and member.bot:
                        continue
                    key = (guild.id, ch.id, member.id)
                    present_keys.add(key)
                    if key not in self.active_sessions:
                        self.active_sessions[key] = now
                        await database.upsert_voice_active_session(guild.id, ch.id, member.id, now)

        # Tutup sesi lama yang user-nya sudah keluar ketika bot sedang offline/restart
        for key in list(self.active_sessions.keys()):
            gid, vcid, uid = key
            if gid not in self.configs:
                continue
            if key in present_keys:
                continue
            joined_at = self.active_sessions.pop(key)
            await database.remove_voice_active_session(gid, vcid, uid)
            guild = bot.get_guild(gid)
            if not guild:
                continue
            duration = max(0, int(now - joined_at))
            await database.record_voice_session_history(
                gid, vcid, uid, joined_at, now, duration
            )
            await self._send_leave_log(
                bot=bot,
                guild=guild,
                user_id=uid,
                channel_id=vcid,
                joined_at=joined_at,
                left_at=now,
                duration=duration,
                note="Sesi ditutup otomatis saat bot online kembali (user sudah turun saat bot restart).",
            )

        # Sinkronkan panel Live Monitor semua server saat bot startup
        for guild in bot.guilds:
            cfg = self.configs.get(guild.id)
            if cfg and cfg.get("live_panel", True):
                await self.refresh_live_panel(bot, guild.id, force=True)

    def _resolve_log_channel(
        self, bot: discord.Client, guild_id: int
    ) -> Optional[discord.TextChannel]:
        cfg = self.configs.get(guild_id)
        if not cfg:
            return None
        guild = bot.get_guild(guild_id)
        if not guild:
            return None
        ch = guild.get_channel(cfg["log_channel_id"])
        if isinstance(ch, (discord.TextChannel, discord.Thread)):
            return ch
        return None

    async def _send_join_log(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        member: discord.Member,
        channel: discord.abc.GuildChannel,
        joined_at: float,
        from_channel: Optional[discord.abc.GuildChannel] = None,
    ):
        log_ch = self._resolve_log_channel(bot, guild.id)
        if not log_ch:
            return
        if guild.me and not log_ch.permissions_for(guild.me).send_messages:
            return

        join_ts = int(joined_at)
        is_move = from_channel is not None
        title = "🔀 Pindah Masuk Voice Channel" if is_move else "🟢 Naik ke Voice Channel"
        color = 0x2ECC71
        origin_text = f"Pindah dari {from_channel.mention}" if from_channel else "Baru bergabung ke voice"

        cfg = self.configs.get(guild.id, {})
        active_in_room = sum(
            1 for m in getattr(channel, "members", [])
            if not (cfg.get("ignore_bots", True) and m.bot)
        )

        embed = discord.Embed(
            title=title,
            color=color,
            timestamp=datetime.now(timezone.utc),
        )
        avatar = str(member.display_avatar.url) if member.display_avatar else None
        embed.set_author(name=f"{member.display_name} (@{member.name})", icon_url=avatar)
        if avatar:
            embed.set_thumbnail(url=avatar)

        embed.description = (
            f"👤 **Member:** {member.mention} (`{member.id}`)\n"
            f"🔊 **Voice Channel:** {channel.mention} (`{channel.name}`)\n"
            f"🚪 **Asal:** {origin_text}\n"
            f"🕒 **Waktu Naik:** <t:{join_ts}:F> (<t:{join_ts}:R>)\n"
            f"👥 **Penghuni Room Sekarang:** `{active_in_room} orang`"
        )
        embed.set_footer(text=f"Khusus Admin  •  {self.brand_name}")

        try:
            await log_ch.send(embed=embed)
        except discord.HTTPException as e:
            logger.warning(f"Gagal mengirim log naik voice di '{guild.name}': {e}")

    async def _send_leave_log(
        self,
        bot: discord.Client,
        guild: discord.Guild,
        user_id: int,
        channel_id: int,
        joined_at: float,
        left_at: float,
        duration: int,
        member: Optional[discord.Member] = None,
        channel: Optional[discord.abc.GuildChannel] = None,
        to_channel: Optional[discord.abc.GuildChannel] = None,
        note: Optional[str] = None,
    ):
        log_ch = self._resolve_log_channel(bot, guild.id)
        if not log_ch:
            return
        if guild.me and not log_ch.permissions_for(guild.me).send_messages:
            return

        if member is None:
            member = guild.get_member(user_id)
        if channel is None:
            channel = guild.get_channel(channel_id)

        summary = await database.get_user_channel_voice_summary(guild.id, channel_id, user_id)

        join_ts = int(joined_at)
        leave_ts = int(left_at)
        is_move = to_channel is not None
        title = "🔀 Pindah dari Voice Channel" if is_move else "🔴 Turun dari Voice Channel"
        color = 0xE67E22 if is_move else 0xE74C3C

        ch_mention = channel.mention if channel else f"<#{channel_id}>"
        ch_name = channel.name if channel else str(channel_id)
        status_out = f"Pindah ke {to_channel.mention} (`{to_channel.name}`)" if to_channel else "Keluar dari Voice"

        embed = discord.Embed(
            title=title,
            color=color,
            timestamp=datetime.now(timezone.utc),
        )

        if member:
            avatar = str(member.display_avatar.url) if member.display_avatar else None
            embed.set_author(name=f"{member.display_name} (@{member.name})", icon_url=avatar)
            if avatar:
                embed.set_thumbnail(url=avatar)
            member_str = f"{member.mention} (`{member.id}`)"
        else:
            embed.set_author(name=f"User ID: {user_id}")
            member_str = f"<@{user_id}> (`{user_id}`)"

        lines = [
            f"👤 **Member:** {member_str}",
            f"🔊 **Voice Channel:** {ch_mention} (`{ch_name}`)",
            f"🚪 **Status Keluar:** {status_out}",
            f"🟢 **Waktu Naik:** <t:{join_ts}:F> (<t:{join_ts}:T>)",
            f"🔴 **Waktu Turun:** <t:{leave_ts}:F> (<t:{leave_ts}:T>)",
        ]
        if note:
            lines.append(f"ℹ️ **Catatan:** *{note}*")
        embed.description = "\n".join(lines)

        embed.add_field(
            name="⏱️ Durasi Naik (Sesi Ini)",
            value=f"**{format_voice_duration(duration)}**\n(`{format_hms(duration)}`)",
            inline=True,
        )
        embed.add_field(
            name="📊 Akumulasi di Channel Ini",
            value=(
                f"Hari ini: **{format_voice_duration(summary['today_seconds'])}**\n"
                f"Total: **{format_voice_duration(summary['total_seconds'])}** ({summary['session_count']} sesi)"
            ),
            inline=True,
        )
        embed.set_footer(text=f"Khusus Admin  •  {self.brand_name}")

        try:
            await log_ch.send(embed=embed)
        except discord.HTTPException as e:
            logger.warning(f"Gagal mengirim log durasi voice di '{guild.name}': {e}")

    async def handle_voice_state_update(
        self,
        bot: discord.Client,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        """Tangani event join/pindah/leave member di voice channel terpantau."""
        before_ch = before.channel
        after_ch = after.channel
        if before_ch == after_ch:
            return  # Abaikan perubahan mute/deaf/stream di dalam channel yang sama

        guild = member.guild
        cfg = self.configs.get(guild.id)
        if not cfg:
            return
        if cfg.get("ignore_bots", True) and member.bot:
            return

        now = time.time()
        before_watched = self.is_channel_watched(guild, before_ch)
        after_watched = self.is_channel_watched(guild, after_ch)

        # 1. User turun / pindah keluar dari voice channel yang dipantau
        if before_watched and before_ch is not None:
            key = (guild.id, before_ch.id, member.id)
            joined_at = self.active_sessions.pop(key, None)
            await database.remove_voice_active_session(guild.id, before_ch.id, member.id)

            note = None
            if joined_at is None:
                joined_at = now
                duration = 0
                note = "Waktu naik tidak tercatat (member masuk sebelum pemantauan dimulai)."
            else:
                duration = max(0, int(now - joined_at))

            await database.record_voice_session_history(
                guild.id, before_ch.id, member.id, joined_at, now, duration
            )
            await self._send_leave_log(
                bot=bot,
                guild=guild,
                user_id=member.id,
                channel_id=before_ch.id,
                joined_at=joined_at,
                left_at=now,
                duration=duration,
                member=member,
                channel=before_ch,
                to_channel=after_ch,
                note=note,
            )

        # 2. User naik / pindah masuk ke voice channel yang dipantau
        if after_watched and after_ch is not None:
            key = (guild.id, after_ch.id, member.id)
            self.active_sessions[key] = now
            await database.upsert_voice_active_session(guild.id, after_ch.id, member.id, now)
            if cfg.get("log_joins", True):
                await self._send_join_log(
                    bot=bot,
                    guild=guild,
                    member=member,
                    channel=after_ch,
                    joined_at=now,
                    from_channel=before_ch,
                )

        # 3. Perbarui panel Live Monitor secara event-driven bila ada perubahan di channel terpantau
        if (before_watched or after_watched) and cfg.get("live_panel", True):
            await self.refresh_live_panel(bot, guild.id, force=False, from_periodic=False)

    def _build_live_panel_embed(self, guild: discord.Guild) -> Tuple[discord.Embed, bool]:
        """Bangun embed Live Voice Monitor yang menggunakan <t:unix:R> agar live tanpa spam API."""
        cfg = self.configs.get(guild.id, {})
        now = time.time()
        now_ts = int(now)

        grouped: Dict[int, List[Tuple[int, float]]] = {}
        for (gid, vcid, uid), joined_at in self.active_sessions.items():
            if gid == guild.id:
                grouped.setdefault(vcid, []).append((uid, joined_at))

        if cfg.get("watch_all"):
            scope_str = "🌐 Semua Voice Channel (kecuali AFK)"
        else:
            watched_ids = sorted(self.watched_channels.get(guild.id, set()))
            scope_str = ", ".join(
                (guild.get_channel(cid).mention if guild.get_channel(cid) else f"`#{cid}`")
                for cid in watched_ids
            ) or "*Belum ada channel dipilih*"

        is_empty = len(grouped) == 0
        if is_empty:
            embed = discord.Embed(
                title="📡 Live Monitor Voice Channel (Admin Only)",
                description=(
                    f"👁️ **Cakupan Pantauan:** {scope_str}\n\n"
                    "⚪ **Belum ada member yang sedang naik di voice channel terpantau saat ini.**\n"
                    "💤 *Auto-update dijeda otomatis (0 request API) hingga ada member masuk.*"
                ),
                color=0x7F8C8D,
                timestamp=datetime.now(timezone.utc),
            )
            embed.add_field(
                name="🕒 Update Terakhir",
                value=f"<t:{now_ts}:F> (<t:{now_ts}:R>)",
                inline=False,
            )
            embed.set_footer(text=f"Khusus Admin  •  Event-Driven + 60s Tick  •  {self.brand_name}")
            return embed, True

        total_active = sum(len(items) for items in grouped.values())
        embed = discord.Embed(
            title=f"📡 Live Monitor Voice Channel — {total_active} Orang Aktif",
            description=(
                f"👁️ **Cakupan Pantauan:** {scope_str}\n"
                f"⚡ *Timer berjalan live via timestamp Discord + refresh berkala tiap 60 detik selama ada yang online.*"
            ),
            color=0x2ECC71,
            timestamp=datetime.now(timezone.utc),
        )

        # Urutkan room terbanyak / berdasarkan posisi channel
        sorted_channels = sorted(
            grouped.items(),
            key=lambda kv: (-len(kv[1]), kv[0]),
        )
        line_count = 0
        for vcid, members_list in sorted_channels:
            ch = guild.get_channel(vcid)
            ch_title = f"🔊 {ch.name} ({len(members_list)} orang)" if ch else f"🔊 Channel #{vcid} ({len(members_list)} orang)"
            lines: List[str] = []
            for uid, joined_at in sorted(members_list, key=lambda x: x[1]):
                if line_count >= 25:
                    break
                dur = max(0, int(now - joined_at))
                join_ts = int(joined_at)
                member = guild.get_member(uid)
                badges = []
                if member and member.voice:
                    if member.voice.self_deaf or member.voice.deaf:
                        badges.append("🎧")
                    elif member.voice.self_mute or member.voice.mute:
                        badges.append("🔇")
                    if member.voice.self_stream:
                        badges.append("📺")
                    if member.voice.self_video:
                        badges.append("📹")
                badge_str = f" {' '.join(badges)}" if badges else ""
                lines.append(
                    f"• <@{uid}>{badge_str} — **{format_voice_duration(dur)}** (`{format_hms(dur)}`) · naik <t:{join_ts}:R> (<t:{join_ts}:t>)"
                )
                line_count += 1

            field_val = "\n".join(lines) if lines else "-"
            if len(field_val) > 1000:
                field_val = field_val[:985] + "\n... *(terpotong)*"
            embed.add_field(name=ch_title, value=field_val, inline=False)

        embed.add_field(
            name="🕒 Update Terakhir",
            value=f"<t:{now_ts}:T> (<t:{now_ts}:R>)",
            inline=False,
        )
        embed.set_footer(text=f"Khusus Admin  •  Event-Driven + 60s Tick  •  {self.brand_name}")
        return embed, False

    async def refresh_live_panel(
        self,
        bot: discord.Client,
        guild_id: int,
        force: bool = False,
        from_periodic: bool = False,
    ) -> Optional[discord.Message]:
        """Perbarui pesan Live Monitor secara ringan dan anti rate-limit."""
        cfg = self.configs.get(guild_id)
        if not cfg or not cfg.get("live_panel", True):
            return None

        lock = self._live_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            cfg = self.configs.get(guild_id)
            if not cfg or not cfg.get("live_panel", True):
                return None

            active_count = self.get_guild_active_count(guild_id)
            now = time.time()

            # Saat loop 60s berjalan: hentikan 100% edit API jika tidak ada orang di voice
            if from_periodic:
                if active_count == 0:
                    return None
                if now - self._last_live_edit_ts.get(guild_id, 0.0) < 45.0:
                    return None
            else:
                # Jangan edit berulang kali untuk state kosong jika panel sudah dalam kondisi kosong
                if not force and active_count == 0 and self._last_live_was_empty.get(guild_id) is True:
                    return None

            guild = bot.get_guild(guild_id)
            if not guild:
                return None
            log_ch = self._resolve_log_channel(bot, guild_id)
            if not log_ch:
                return None
            if guild.me:
                perms = log_ch.permissions_for(guild.me)
                if not perms.view_channel or not perms.send_messages or not perms.embed_links:
                    return None

            embed, is_empty = self._build_live_panel_embed(guild)
            msg_id = cfg.get("live_message_id")
            msg: Optional[discord.Message] = None

            if msg_id:
                try:
                    msg = await log_ch.fetch_message(int(msg_id))
                    await msg.edit(embed=embed)
                    self._last_live_edit_ts[guild_id] = time.time()
                    self._last_live_was_empty[guild_id] = is_empty
                    return msg
                except discord.NotFound:
                    msg = None
                except discord.HTTPException as e:
                    logger.debug(f"Gagal edit pesan Live Monitor guild {guild_id}: {e}")
                    return None

            # Belum ada pesan atau sudah terhapus -> buat baru & pin diam-diam
            try:
                msg = await log_ch.send(embed=embed)
                cfg["live_message_id"] = msg.id
                await database.update_voice_log_live_message(guild_id, msg.id)
                self._last_live_edit_ts[guild_id] = time.time()
                self._last_live_was_empty[guild_id] = is_empty
                if guild.me and log_ch.permissions_for(guild.me).manage_messages:
                    try:
                        await msg.pin(reason="Pin Live Monitor Voice Channel (Khusus Admin)")
                    except discord.HTTPException:
                        pass
                return msg
            except discord.HTTPException as e:
                logger.warning(f"Gagal membuat pesan Live Monitor di '{guild.name}': {e}")
                return None

    async def refresh_active_live_panels(self, bot: discord.Client):
        """Dipanggil setiap 60 detik; hanya menyentuh server yang sedang ada member aktif di voice."""
        for gid, cfg in list(self.configs.items()):
            if not cfg.get("live_panel", True):
                continue
            if self.get_guild_active_count(gid) == 0:
                continue  # 0 orang di voice = 0 API request!
            await self.refresh_live_panel(bot, gid, force=False, from_periodic=True)
