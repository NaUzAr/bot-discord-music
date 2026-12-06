"""
🎵 Discord Music & 24/7 Voice Companion Bot
- Full Music Player ala Rythm (Play, Search Dropdown, Queue, Skip, Pause, Resume, Volume, Loop)
- 24/7 Keep-Online Voice Keeper with Auto-Reconnect
- Pomodoro Voice Study Companion with Bell Chimes
- Voice Activity Tracker & Voice Leaderboard (SQLite)
"""

import os
import re
import random
import asyncio
import time
import logging
from datetime import datetime, timezone
from typing import Optional, Dict, List, Any, Union
import shutil

from dotenv import load_dotenv

# Load env variables segera sebelum modul lokal dimuat
load_dotenv()

import discord
from discord import app_commands
from discord.ext import tasks

import database
from music_player import (
    Song,
    YTDLSource,
    GuildMusicQueue,
    SearchSelectView,
    GenreSelectView,
    FilterSelectView,
    GENRE_PLAYLISTS,
    AUDIO_FILTERS,
    get_ffmpeg_options,
    FFMPEG_OPTIONS,
    FFMPEG_EXECUTABLE,
    InterruptableVolumeTransformer,
    create_audio_source,
    format_duration,
    is_playlist_url,
    resolve_spotify_track,
    is_same_song,
)
from pomodoro import PomodoroManager
from ai_playlist import generate_ai_playlist, recommend_next_song, CANDIDATE_MODELS
from lyrics_manager import (
    get_lyrics,
    chunk_lyrics,
    LyricsPaginationView,
    clean_song_title,
    parse_lrc,
)
from web_dashboard import start_web_server
from sleep_timer import SleepTimerManager, SleepTimerSession, SleepTimerSelectView
from podcast_manager import (
    PODCAST_CATEGORIES,
    search_podcast_episodes,
    PodcastSelectView,
    PodcastCategoryView,
)
from message_logger import MessageLogger
from mirror_manager import ChannelMirrorManager
from voice_logger import (
    VoiceChannelLogger,
    format_voice_duration,
    format_hms,
    is_admin_only_channel,
    lock_channel_for_admin_only,
    create_admin_only_log_channel,
)

import sys
import signal

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ─── Environment & Logging ───────────────────────────────────────────
load_dotenv()
TOKEN = os.getenv("DISCORD_MUSIC_TOKEN") or os.getenv("DISCORD_TOKEN")

if not TOKEN:
    print("❌ ERROR: DISCORD_MUSIC_TOKEN atau DISCORD_TOKEN tidak ditemukan di .env!")
    print("   Buka file .env dan tambahkan token bot kamu.")
    exit(1)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("RythmVoiceCompanion")

# File logging — simpan log ke file untuk debugging produksi
os.makedirs("logs", exist_ok=True)
_file_handler = logging.FileHandler("logs/bot.log", encoding="utf-8", mode="a")
_file_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
_file_handler.setLevel(logging.INFO)
logging.getLogger().addHandler(_file_handler)

# ─── 🔕 Global Silent Mode: Otomatis Jadikan Setiap Pesan Silent ─────────
# Menghilangkan suara ping / push notifikasi Discord di HP & Desktop untuk SEMUA pesan bot
_orig_messageable_send = discord.abc.Messageable.send
async def _silent_messageable_send(self, *args, **kwargs):
    kwargs.setdefault("silent", True)
    return await _orig_messageable_send(self, *args, **kwargs)
discord.abc.Messageable.send = _silent_messageable_send

_orig_interaction_send_message = discord.InteractionResponse.send_message
async def _silent_interaction_send_message(self, *args, **kwargs):
    kwargs.setdefault("silent", True)
    return await _orig_interaction_send_message(self, *args, **kwargs)
discord.InteractionResponse.send_message = _silent_interaction_send_message

_orig_webhook_send = discord.Webhook.send
async def _silent_webhook_send(self, *args, **kwargs):
    kwargs.setdefault("silent", True)
    return await _orig_webhook_send(self, *args, **kwargs)
discord.Webhook.send = _silent_webhook_send

# ─── 🎨 Design System: Branding & Color Palette ─────────────────────
class Theme:
    """Palet warna konsisten untuk semua embed bot."""
    PLAYING    = 0x9B59B6  # Ungu elegan — sedang memutar
    QUEUED     = 0x2ECC71  # Hijau segar — ditambahkan ke antrean
    INFO       = 0x3498DB  # Biru lembut — informasi umum
    AI         = 0xF39C12  # Emas warm — AI / smart features
    RADIO      = 0xE91E63  # Pink vibrant — radio / genre
    ERROR      = 0xE74C3C  # Merah — error
    SUCCESS    = 0x2ECC71  # Hijau — sukses
    POMODORO_W = 0xE74C3C  # Merah — fokus kerja
    POMODORO_B = 0x27AE60  # Hijau — istirahat
    IDLE       = 0x95A5A6  # Abu — idle
    LEADERBOARD = 0xF1C40F # Kuning — leaderboard
    BRAND_NAME = "by pallpalee"
    SEPARATOR  = "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    SEPARATOR_THIN = "─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─"


def styled_embed(
    title: str,
    description: str = "",
    color: int = Theme.INFO,
    *,
    footer_text: str = "",
    footer_icon: str = None,
    thumbnail: str = None,
) -> discord.Embed:
    """Membuat embed dengan styling konsisten."""
    embed = discord.Embed(title=title, description=description, color=color)
    if footer_text:
        embed.set_footer(text=f"{footer_text}  •  {Theme.BRAND_NAME}", icon_url=footer_icon)
    else:
        embed.set_footer(text=Theme.BRAND_NAME)
    if thumbnail:
        embed.set_thumbnail(url=thumbnail)
    return embed


def add_safe_fields(
    embed: discord.Embed,
    name: str,
    lines: List[str],
    max_chars: int = 950,
    inline: bool = False,
):
    """
    Menambahkan list of strings (lines) ke embed fields secara aman,
    memecahnya ke beberapa field jika total panjang melebihi max_chars (Discord limit 1024).
    Mencegah crash HTTPException 400 (50035): In embeds.0.fields.X.value: Must be 1024 or fewer in length.
    """
    if not lines:
        return

    chunks = []
    current_chunk = []
    current_len = 0

    for line in lines:
        safe_line = line if len(line) <= max_chars else line[: max_chars - 3] + "..."
        line_len = len(safe_line) + 1  # include newline
        if current_len + line_len > max_chars and current_chunk:
            chunks.append("\n".join(current_chunk))
            current_chunk = [safe_line]
            current_len = line_len
        else:
            current_chunk.append(safe_line)
            current_len += line_len

    if current_chunk:
        chunks.append("\n".join(current_chunk))

    for idx, chunk in enumerate(chunks):
        field_name = name if idx == 0 else f"{name} (Lanjutan)"
        embed.add_field(name=field_name, value=chunk, inline=inline)


def _has_log_admin_perm(member: discord.abc.User) -> bool:
    """Cek apakah member memiliki hak Administrator atau Manage Server."""
    if not isinstance(member, discord.Member):
        return False
    perms = member.guild_permissions
    return perms.administrator or perms.manage_guild


def _validate_log_channel(guild: discord.Guild, channel: Any) -> Optional[str]:
    """Validasi izin bot pada channel log; mengembalikan pesan error atau None jika valid."""
    if not isinstance(channel, (discord.TextChannel, discord.VoiceChannel)):
        return "❌ Channel tujuan harus berupa Text Channel atau Voice Channel."
    if not guild.me:
        return "❌ Tidak dapat memverifikasi izin bot."
    perms = channel.permissions_for(guild.me)
    missing = []
    if not perms.view_channel:
        missing.append("View Channel")
    if not perms.send_messages:
        missing.append("Send Messages")
    if not perms.embed_links:
        missing.append("Embed Links")
    if missing:
        return f"❌ Bot kekurangan izin di {channel.mention}: `{', '.join(missing)}`."
    return None


def _build_log_status_embed(guild: discord.Guild, msg_logger: MessageLogger) -> discord.Embed:
    """Bangun embed status konfigurasi log hapus pesan untuk server."""
    cfg = msg_logger.get_config(guild.id)
    if not cfg:
        return styled_embed(
            title="📝 Status Log Hapus Pesan",
            description=(
                "⚪ **Status:** Nonaktif\n\n"
                "Gunakan `/loghapus set channel:#nama-channel` atau `!logset #nama-channel` "
                "untuk mulai mencatat pesan yang dihapus & diedit."
            ),
            color=Theme.IDLE,
        )

    ch = guild.get_channel(cfg["log_channel_id"])
    ch_display = ch.mention if ch else f"`Channel tidak ditemukan ({cfg['log_channel_id']})`"
    edit_str = "✅ Aktif" if cfg.get("log_edits", True) else "⏹️ Mati"
    tag_str = "✅ Aktif" if cfg.get("tag_on_delete", True) else "⏹️ Mati"
    bot_str = "✅ Ya (Abaikan Bot)" if cfg.get("ignore_bots", True) else "❌ Tidak (Catat Bot juga)"
    audit_perm = "✅ Aktif" if (guild.me and guild.me.guild_permissions.view_audit_log) else "⚠️ Tidak Ada Izin View Audit Log"

    return styled_embed(
        title="📝 Status Log Hapus Pesan",
        description=(
            f"🟢 **Status:** Aktif\n"
            f"📺 **Channel Log:** {ch_display}\n"
            f"🗣️ **Tag 'hayo hapus apa':** {tag_str}\n"
            f"✏️ **Log Edit Pesan:** {edit_str}\n"
            f"🤖 **Abaikan Pesan Bot:** {bot_str}\n"
            f"🕵️ **Deteksi Penghapus (Audit Log):** {audit_perm}\n"
            f"💾 **Pesan di Cache RAM:** `{len(msg_logger.ram_cache)} pesan`"
        ),
        color=Theme.SUCCESS,
    )


def _resolve_mirror_channel(
    bot_client: discord.Client,
    channel_obj: Optional[Union[discord.TextChannel, discord.VoiceChannel]],
    channel_id_str: Optional[str],
) -> Optional[Union[discord.TextChannel, discord.VoiceChannel]]:
    """Resolusi channel baik dari argumen channel langsung maupun string ID."""
    if channel_obj is not None:
        return channel_obj
    if channel_id_str and channel_id_str.strip().isdigit():
        ch = bot_client.get_channel(int(channel_id_str.strip()))
        if isinstance(ch, (discord.TextChannel, discord.VoiceChannel)):
            return ch
    return None


def _validate_mirror_pair(
    bot_client: "RythmVoiceBot",
    actor: discord.abc.User,
    source_ch: Optional[Union[discord.TextChannel, discord.VoiceChannel]],
    target_ch: Optional[Union[discord.TextChannel, discord.VoiceChannel]],
) -> Optional[str]:
    """Validasi pasangan channel sumber & tujuan mirror termasuk izin lintas server."""
    if not isinstance(source_ch, (discord.TextChannel, discord.VoiceChannel)) or not isinstance(target_ch, (discord.TextChannel, discord.VoiceChannel)):
        return "❌ Channel sumber dan tujuan harus berupa Text Channel atau Voice Channel yang dapat diakses bot."
    if source_ch.id == target_ch.id:
        return "❌ Channel sumber dan channel tujuan tidak boleh sama!"
    if bot_client.mirror_manager.has_reverse_mirror(source_ch.id, target_ch.id):
        return "❌ Aturan mirror dua arah tidak diizinkan agar tidak terjadi loop pesan!"

    # Cek izin admin pada server sumber dan tujuan (wajib bila lintas server)
    for g in {source_ch.guild, target_ch.guild}:
        member = g.get_member(actor.id)
        if not _has_log_admin_perm(member):
            return f"❌ Kamu harus memiliki izin Admin / `Manage Server` di server **{g.name}**."

    if source_ch.guild.me:
        sp = source_ch.permissions_for(source_ch.guild.me)
        if not sp.view_channel or not sp.read_message_history:
            return f"❌ Bot membutuhkan izin `View Channel` & `Read Message History` di {source_ch.mention}."
    if target_ch.guild.me:
        tp = target_ch.permissions_for(target_ch.guild.me)
        if not tp.view_channel or not tp.manage_webhooks:
            return f"❌ Bot membutuhkan izin `View Channel` & `Manage Webhooks` di {target_ch.mention}."

    return None


def _build_mirror_list_embed(
    bot_client: discord.Client,
    guild: discord.Guild,
    mirror_manager: ChannelMirrorManager,
) -> discord.Embed:
    """Bangun embed daftar aturan mirror channel untuk server ini."""
    mirrors = mirror_manager.get_guild_mirrors(guild.id)
    if not mirrors:
        return styled_embed(
            title="🪞 Daftar Channel Mirror",
            description=(
                "⚪ Belum ada aturan mirror yang terdaftar di server ini.\n\n"
                "Gunakan `/mirror add sumber:#channel-a tujuan:#channel-b` atau "
                "`!mirror #channel-a #channel-b` untuk mulai mencerminkan chat via Webhook."
            ),
            color=Theme.IDLE,
        )

    lines = []
    for m in mirrors:
        status = "🟢 Aktif" if m["enabled"] else "⏸️ Dijeda"
        src_ch = bot_client.get_channel(m["source_channel_id"])
        tgt_ch = bot_client.get_channel(m["target_channel_id"])
        src_label = src_ch.mention if src_ch else f"`#{m['source_channel_id']}`"
        tgt_label = tgt_ch.mention if tgt_ch else f"`#{m['target_channel_id']}`"
        if m["source_guild_id"] != m["target_guild_id"]:
            src_g = bot_client.get_guild(m["source_guild_id"])
            tgt_g = bot_client.get_guild(m["target_guild_id"])
            src_label += f" ({src_g.name if src_g else m['source_guild_id']})"
            tgt_label += f" ({tgt_g.name if tgt_g else m['target_guild_id']})"
        opts = []
        opts.append("Abaikan Bot" if m["ignore_bots"] else "Catat Bot")
        if m.get("show_source"):
            opts.append("Tag Asal")
        lines.append(
            f"**ID `#{m['id']}`** · {status}\n"
            f"  {src_label} ➡️ {tgt_label} *({', '.join(opts)})*"
        )

    embed = styled_embed(
        title=f"🪞 Daftar Channel Mirror — {guild.name}",
        description=f"Total: **{len(mirrors)} aturan** aktif/terdaftar:\n",
        color=Theme.INFO,
    )
    add_safe_fields(embed, name="📌 Rute Webhook Mirror", lines=lines, max_chars=950, inline=False)
    embed.set_footer(text=f"Kelola via /mirror toggle atau /mirror remove  •  {Theme.BRAND_NAME}")
    return embed


def _is_strict_admin(member: Any) -> bool:
    """Cek apakah user memiliki izin Administrator (khusus Admin & Pemilik Server)."""
    if not isinstance(member, discord.Member):
        return False
    return member.guild_permissions.administrator


def _build_voicelog_status_embed(guild: discord.Guild, vlogger: VoiceChannelLogger) -> discord.Embed:
    """Bangun embed status log durasi voice channel untuk Admin."""
    cfg = vlogger.get_config(guild.id)
    if not cfg:
        return styled_embed(
            title="🎙️ Status Log Durasi Voice (Admin)",
            description=(
                "⚪ **Status:** Nonaktif\n\n"
                "Gunakan `/voicelog set voice:#nama-voice` untuk mulai mencatat durasi member naik di voice channel tertentu.\n"
                "*(Jika `channel_log` dikosongkan, bot otomatis membuat `#🔒log-voice-admin` yang hanya bisa dibuka Admin).*"
            ),
            color=Theme.IDLE,
        )

    log_ch = guild.get_channel(cfg["log_channel_id"])
    if log_ch:
        priv_str = "🔐 Khusus Admin (`@everyone` diblokir)" if is_admin_only_channel(guild, log_ch) else "⚠️ Terbuka (jalankan `/voicelog lock`)"
        ch_display = f"{log_ch.mention} — {priv_str}"
    else:
        ch_display = f"`Channel tidak ditemukan ({cfg['log_channel_id']})`"

    if cfg.get("watch_all"):
        targets_str = "🌐 **Semua Voice Channel** (kecuali AFK)"
    else:
        target_ids = sorted(vlogger.get_watched_channels(guild.id))
        if target_ids:
            parts = []
            for cid in target_ids:
                vc_ch = guild.get_channel(cid)
                parts.append(vc_ch.mention if vc_ch else f"`#{cid}`")
            targets_str = ", ".join(parts)
        else:
            targets_str = "⚠️ *Belum ada voice channel dipilih (`/voicelog watch`)*"

    active_count = sum(1 for (gid, _, _) in vlogger.active_sessions if gid == guild.id)
    joins_str = "✅ Catat Naik & Turun" if cfg.get("log_joins", True) else "🔴 Hanya Saat Turun (+ Durasi)"
    bots_str = "✅ Ya" if cfg.get("ignore_bots", True) else "❌ Tidak"
    live_on = cfg.get("live_panel", True)
    live_msg_id = cfg.get("live_message_id")
    if live_on and live_msg_id and log_ch:
        live_str = f"✅ Aktif ([Buka Panel Live](https://discord.com/channels/{guild.id}/{log_ch.id}/{live_msg_id}))"
    elif live_on:
        live_str = "✅ Aktif (Menunggu pesan panel)"
    else:
        live_str = "⏹️ Mati (`/voicelog live`)"

    return styled_embed(
        title="🎙️ Status Log Durasi Voice (Admin)",
        description=(
            f"🟢 **Status:** Aktif\n"
            f"🔐 **Channel Log:** {ch_display}\n"
            f"📡 **Panel Live Monitor:** {live_str}\n"
            f"🔊 **Voice Dipantau:** {targets_str}\n"
            f"📝 **Mode Log:** {joins_str}\n"
            f"🤖 **Abaikan Bot:** {bots_str}\n"
            f"👥 **Sedang Naik Sekarang:** `{active_count} sesi aktif`"
        ),
        color=Theme.SUCCESS,
    )


def build_now_playing_embed(
    song: Song,
    queue: GuildMusicQueue,
    voice_client: Optional[discord.VoiceClient] = None,
    connected_since: Optional[datetime] = None,
) -> discord.Embed:
    """Membangun embed Now Playing yang bersih, sederhana, dan rapi."""
    artist_display = song.uploader if song.uploader and song.uploader != "Unknown Artist" else None
    artist_text = f"oleh **{artist_display}**" if artist_display else ""

    desc = f"**[{song.title}]({song.webpage_url})**"
    if artist_text:
        desc += f"\n{artist_text}"

    is_pod = getattr(song, "is_podcast", False)
    header_title = "🎙️ Sedang Mengudara (Podcast)" if is_pod else "🎶 Sedang Memutar"
    embed_color = Theme.RADIO if is_pod else Theme.PLAYING

    embed = discord.Embed(
        title=header_title,
        description=desc,
        color=embed_color,
    )
    if song.thumbnail:
        embed.set_thumbnail(url=song.thumbnail)

    # Info kurasi jika lagu diputar via rekomendasi AutoPlay
    ai_ctx = getattr(song, "ai_context", None)
    if ai_ctx and isinstance(ai_ctx, dict):
        theme_str = ai_ctx.get("theme", "")
        reason_str = ai_ctx.get("reason", "")
        ai_desc = []
        is_yt = "YouTube" in theme_str
        header = "▶️ Rekomendasi YouTube Autoplay" if is_yt else "🤖 Rekomendasi AI AutoPlay"
        if theme_str and not is_yt:
            ai_desc.append(f"🏷️ **Vibe:** `{theme_str}`")
        if reason_str:
            ai_desc.append(f"💡 *\"{reason_str}\"*")
        if ai_desc:
            embed.add_field(name=header, value="\n".join(ai_desc), inline=False)

    # Info status sederhana dalam 1 baris
    auto_status = "ON" if queue.autoplay else "OFF"
    info_items = [f"⏱️ `{song.duration_str}`", f"📻 Auto: `{auto_status}`"]
    if queue.queue:
        info_items.append(f"📜 Antrean: `{len(queue.queue)}`")
    if song.requester:
        info_items.append(f"Diminta oleh {song.requester.mention}")

    embed.add_field(name="", value="  •  ".join(info_items), inline=False)
    embed.set_footer(text=Theme.BRAND_NAME)
    return embed


class RythmVoiceBot(discord.Client):
    """Bot musik serbaguna dengan 24/7 voice stay, Pomodoro, dan Voice Tracker."""

    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.voice_states = True
        intents.guilds = True
        intents.members = True

        super().__init__(
            intents=intents,
            max_messages=5000,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.tree = app_commands.CommandTree(self)

        # Voice & Keep-alive tracking
        self.voice_clients_dict: Dict[int, discord.VoiceClient] = {}
        self.target_channels: Dict[int, int] = {}  # guild_id -> channel_id
        self.connected_since: Dict[int, datetime] = {}
        self.reconnect_attempts: Dict[int, int] = {}

        # Music queues
        self.music_queues: Dict[int, GuildMusicQueue] = {}

        # Pomodoro Manager
        self.pomodoro = PomodoroManager(self.get_guild_voice_client)

        # Sleep Timer Manager
        self.sleep_timer = SleepTimerManager()

        # Message Delete & Edit Logger
        self.msg_logger = MessageLogger(brand_name=Theme.BRAND_NAME)

        # Channel Mirroring Proxy Manager
        self.mirror_manager = ChannelMirrorManager(ref_lookup=self.msg_logger.ram_cache.get)

        # Voice Channel Duration & Session Logger (Admin Only)
        self.voice_logger = VoiceChannelLogger(brand_name=Theme.BRAND_NAME)
        self.start_time = time.time()

    def get_guild_voice_client(self, guild_id: int) -> Optional[discord.VoiceClient]:
        """Ambil voice client aktif untuk guild (sinkron otomatis dengan discord.Guild.voice_client)."""
        vc = self.voice_clients_dict.get(guild_id)
        if vc and vc.is_connected():
            return vc
        guild = self.get_guild(guild_id)
        if guild and guild.voice_client and guild.voice_client.is_connected():
            self.voice_clients_dict[guild_id] = guild.voice_client
            if guild_id not in self.connected_since:
                self.connected_since[guild_id] = datetime.now(timezone.utc)
            return guild.voice_client
        return None

    def get_queue(self, guild_id: int) -> GuildMusicQueue:
        """Ambil atau inisialisasi queue musik untuk guild."""
        if guild_id not in self.music_queues:
            self.music_queues[guild_id] = GuildMusicQueue(guild_id)
        return self.music_queues[guild_id]

    async def setup_hook(self):
        """Inisialisasi database, persistent views, web dashboard, dan sinkronisasi slash commands."""
        await database.init_db()
        await self.msg_logger.load_configs()
        await self.mirror_manager.load_mirrors()
        await self.voice_logger.load()
        self.add_view(MusicControlView(bot_instance=self))
        await self.tree.sync()
        logger.info("✅ Slash commands & Persistent views berhasil di-sync!")
        port = int(os.getenv("PORT", "8080"))
        self.loop.create_task(start_web_server(self, port=port))

    async def close(self):
        """Graceful shutdown: disconnect semua voice client & cleanup bersih."""
        logger.info("🛑 Memulai graceful shutdown bot...")
        for gid, vc in list(self.voice_clients_dict.items()):
            try:
                if vc.is_connected():
                    await vc.disconnect(force=True)
            except Exception as e:
                logger.warning(f"Error disconnect voice guild {gid}: {e}")
        await self.msg_logger.close()
        await self.mirror_manager.close()
        await super().close()
        logger.info("👋 Bot berhasil dimatikan secara bersih (graceful shutdown).")

    async def on_ready(self):
        logger.info(f"✅ Bot logged in as {self.user}")
        logger.info(f"🌐 Terhubung ke {len(self.guilds)} server")

        # Sinkronkan kembali voice client yang sudah ada jika bot restart saat sedang di voice
        for guild in self.guilds:
            if guild.voice_client and guild.voice_client.is_connected():
                self.voice_clients_dict[guild.id] = guild.voice_client
                if guild.id not in self.connected_since:
                    self.connected_since[guild.id] = datetime.now(timezone.utc)
                if guild.voice_client.channel:
                    self.target_channels[guild.id] = guild.voice_client.channel.id
                logger.info(f"🔊 Sinkronisasi voice client yang sudah aktif: '{guild.voice_client.channel.name}' di '{guild.name}'")

        # Bersihkan duplikasi guild commands jika pernah ada yang tersimpan di server
        for guild in self.guilds:
            try:
                guild_cmds = await self.tree.fetch_commands(guild=guild)
                if guild_cmds:
                    self.tree.clear_commands(guild=guild)
                    await self.tree.sync(guild=guild)
                    logger.info(f"🧹 Berhasil membersihkan {len(guild_cmds)} duplikasi guild commands di '{guild.name}'")
            except Exception as e:
                logger.debug(f"Pengecekan guild commands di '{guild.name}': {e}")

        logger.info(f"⚡ Global commands aktif di {len(self.guilds)} server.")

        # Muat target 24/7 channels dari database SQLite agar otomatis terhubung setelah restart
        try:
            saved_247 = await database.get_all_247_channels()
            for gid, cid in saved_247.items():
                self.target_channels[gid] = cid
                logger.info(f"💾 Memuat saved 24/7 channel: {cid} untuk Guild {gid}")
        except Exception as e:
            logger.warning(f"Gagal memuat saved 24/7 channels: {e}")

        # Otomatis join ke voice channel 24/7 yang tersimpan jika belum terkoneksi
        for gid, cid in list(self.target_channels.items()):
            guild = self.get_guild(gid)
            if guild and not guild.voice_client:
                channel = guild.get_channel(cid)
                if not channel:
                    try:
                        channel = await self.fetch_channel(cid)
                    except Exception:
                        channel = None
                if channel:
                    try:
                        logger.info(f"🎙️ Auto-joining saved 24/7 channel '{channel.name}' di '{guild.name}'...")
                        vc = await channel.connect(self_deaf=False, timeout=20.0)
                        self.voice_clients_dict[gid] = vc
                        self.connected_since[gid] = datetime.now(timezone.utc)
                        self.reconnect_attempts[gid] = 0
                        logger.info(f"✅ Berhasil terhubung ke 24/7 channel '{channel.name}' di '{guild.name}'")
                        queue = self.get_queue(gid)
                        if queue.autoplay and not queue.manual_stopped and not queue.queue:
                            asyncio.create_task(handle_autoplay(gid))
                    except Exception as e:
                        logger.warning(f"Gagal auto-connect ke 24/7 channel '{channel.name}': {e}")

        # Mulai background tasks
        if not self.reconnect_loop.is_running():
            self.reconnect_loop.start()
        if not self.flush_voice_activity_loop.is_running():
            self.flush_voice_activity_loop.start()
        if not self.refresh_voice_live_loop.is_running():
            self.refresh_voice_live_loop.start()

        # Sinkronkan sesi log durasi voice terhadap member yang sedang di voice saat startup
        asyncio.create_task(self.voice_logger.sync_on_ready(self))

        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.listening,
                name="🎵 /play | 🌙 /sleep | 🍅 /pomodoro",
            )
        )

    # ─── Event Voice State Update (Tracker & Reconnect) ───────────────
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        # 1. Deteksi bot disconnect tidak sengaja / kicked / moved
        if member.id == self.user.id:
            guild_id = member.guild.id
            if before.channel is not None and after.channel is None:
                logger.warning(
                    f"⚠️ Bot terputus dari voice channel '{before.channel.name}' di '{before.channel.guild.name}'."
                )
                self.voice_clients_dict.pop(guild_id, None)
                self.connected_since.pop(guild_id, None)

                # Reset status presence & pomodoro
                self.pomodoro.stop_session(guild_id)
                asyncio.create_task(update_voice_channel_status(before.channel.id, None))
                asyncio.create_task(update_bot_presence(None))
            elif after.channel is not None:
                # Bot dipindahkan atau baru bergabung ke channel
                self.target_channels[guild_id] = after.channel.id
                self.reconnect_attempts[guild_id] = 0
                asyncio.create_task(database.save_247_channel(guild_id, after.channel.id))
                if member.guild.voice_client:
                    self.voice_clients_dict[guild_id] = member.guild.voice_client
            return

        # 2. Catat log durasi naik/turun member pada voice channel terpantau (khusus Admin)
        await self.voice_logger.handle_voice_state_update(self, member, before, after)

    # ─── Event Message (Cache Logger & Prefix Command Fallback) ───────
    async def on_message(self, message: discord.Message):
        if not message.guild:
            return

        # Rekam pesan masuk untuk log hapus/edit pesan (termasuk filter ignore_bots internal)
        self.msg_logger.record_message(message)

        # Teruskan pesan ke mirror webhook jika channel sumber aktif di-mirror
        asyncio.create_task(self.mirror_manager.handle_message(self, message))

        if message.author.bot:
            return

        content = message.content.strip()
        lower_content = content.lower()

        # Command !sync: bersihkan duplikasi guild commands dan sinkronkan global commands
        if lower_content in ["!sync", "!clearsync"]:
            try:
                self.tree.clear_commands(guild=message.guild)
                await self.tree.sync(guild=message.guild)
                synced = await self.tree.sync()
                await message.reply(
                    f"⚡ **Berhasil membersihkan duplikasi slash commands dan menyinkronkan {len(synced)} commands!**\n"
                    f"Jika di Discord masih terlihat dobel, tekan `Ctrl + R` (Discord Desktop) untuk refresh tampilan."
                )
            except Exception as e:
                await message.reply(f"❌ Gagal sinkronisasi: `{e}`")
            return

        # Command !sleep atau !sleeptimer
        if lower_content.startswith("!sleep") or lower_content.startswith("!sleeptimer"):
            parts = content.split()
            subcmd = parts[1].lower() if len(parts) > 1 else ""

            if subcmd in ["cancel", "stop", "batal", "-cancel"]:
                cancelled = self.sleep_timer.cancel_timer(message.guild.id)
                if cancelled:
                    await message.reply(f"🛑 Sleep timer ({cancelled.minutes}m) berhasil dibatalkan!")
                else:
                    await message.reply("ℹ️ Tidak ada sleep timer yang sedang aktif.")
                return

            if subcmd in ["status", "cek", "-status"]:
                session = self.sleep_timer.get_session(message.guild.id)
                if session and session.is_active:
                    await message.reply(f"📊 Sleep timer aktif: sisa `{session.remaining_str}` (Tindakan: `{session.action}`).")
                else:
                    await message.reply("ℹ️ Tidak ada sleep timer yang sedang aktif.")
                return

            if subcmd.isdigit():
                minutes = int(subcmd)
                session = self.sleep_timer.start_timer(
                    guild_id=message.guild.id,
                    minutes=minutes,
                    action="kick_user",
                    text_channel=message.channel,
                    started_by=message.author,
                    on_trigger_callback=handle_sleep_timer_trigger,
                )
                embed = styled_embed(
                    title="🌙 Sleep Timer Berhasil Dipasang!",
                    description=(
                        f"⏱️ **Durasi:** `{minutes} menit`\n"
                        f"🎯 **Tindakan:** `Stop musik & disconnect saya dari voice`\n"
                        f"⌛ **Selesai dalam:** `{session.remaining_str}`\n\n"
                        f"💡 *Ketik `!sleep-cancel` jika ingin membatalkan kapan saja.*"
                    ),
                    color=Theme.SUCCESS,
                )
                await message.reply(embed=embed)
                return

            # Tampilkan menu dropdown interaktif
            current_session = self.sleep_timer.get_session(message.guild.id)
            desc_lines = [
                "### 🌙 Pengatur Waktu Tidur (Sleep Timer)",
                Theme.SEPARATOR,
                "Atur timer otomatis agar musik berhenti dan/atau akunmu disconnect dari voice saat tidur lelap.\n",
            ]
            if current_session and current_session.is_active:
                desc_lines.append(
                    f"🟢 **Timer Sedang Aktif!**\n"
                    f"Sisa waktu: **`{current_session.remaining_str}`**\n"
                    f"Tindakan: `{current_session.action}`\n\n"
                    "Pilih waktu baru di bawah atau tekan tombol merah untuk membatalkan."
                )
            else:
                desc_lines.append(
                    "Pilih durasi waktu dan tindakan yang kamu inginkan dari menu di bawah:"
                )

            embed = discord.Embed(
                title="",
                description="\n".join(desc_lines),
                color=0x34495E,
            )

            async def on_set(select_inter: discord.Interaction, minutes: int, action: str, view_inst):
                session = self.sleep_timer.start_timer(
                    guild_id=message.guild.id,
                    minutes=minutes,
                    action=action,
                    text_channel=message.channel,
                    started_by=select_inter.user,
                    on_trigger_callback=handle_sleep_timer_trigger,
                )
                action_desc = "Stop musik & disconnect saya dari voice" if action == "kick_user" else ("Bot keluar voice" if action == "leave" else "Hanya stop musik")
                res_embed = styled_embed(
                    title="🌙 Sleep Timer Berhasil Dipasang!",
                    description=(
                        f"⏱️ **Durasi:** `{minutes} menit`\n"
                        f"🎯 **Tindakan:** `{action_desc}`\n"
                        f"⌛ **Selesai dalam:** `{session.remaining_str}`\n\n"
                        f"Selamat beristirahat dan tidur nyenyak! 💤✨"
                    ),
                    color=Theme.SUCCESS,
                )
                await select_inter.response.edit_message(embed=res_embed, view=view_inst)

            async def on_cancel(cancel_inter: discord.Interaction, view_inst):
                self.sleep_timer.cancel_timer(message.guild.id)
                res_embed = styled_embed(
                    title="🛑 Sleep Timer Dibatalkan",
                    description="Timer tidur telah dimatikan. Musik akan terus berputar secara normal.",
                    color=Theme.INFO,
                )
                await cancel_inter.response.edit_message(embed=res_embed, view=view_inst)

            view = SleepTimerSelectView(message.author, current_session, on_set, on_cancel)
            await message.reply(embed=embed, view=view)
            return

        # Command !nowplaying atau !np untuk memunculkan player terbaru dengan tombol Sleep Timer
        if lower_content in ["!np", "!nowplaying", "!player"]:
            queue = self.get_queue(message.guild.id)
            if not queue.current:
                await message.reply("❌ Tidak ada lagu yang sedang diputar saat ini!")
                return
            embed = build_now_playing_embed(
                song=queue.current,
                queue=queue,
                voice_client=self.get_guild_voice_client(message.guild.id),
                connected_since=self.connected_since.get(message.guild.id),
            )
            view = MusicControlView(guild_id=message.guild.id, bot_instance=self)
            await message.reply(
                embed=embed,
                view=view,
                silent=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        # Command !leave atau !dc untuk mengeluarkan bot dari voice channel
        if lower_content in ["!leave", "!dc", "!disconnect", "!keluar"]:
            vc = self.get_guild_voice_client(message.guild.id)
            if not vc or not vc.is_connected():
                await message.reply("ℹ️ Bot tidak sedang berada di voice channel.")
                return
            self.target_channels.pop(message.guild.id, None)
            self.connected_since.pop(message.guild.id, None)
            self.voice_clients_dict.pop(message.guild.id, None)
            self.pomodoro.stop_session(message.guild.id)
            self.get_queue(message.guild.id).clear()
            if vc.channel:
                await update_voice_channel_status(vc.channel.id, None)
            await update_bot_presence(None)
            await vc.disconnect()
            await message.reply("👋 Bot telah keluar dari voice channel.")
            return

        # Command !stop
        if lower_content in ["!stop", "!hentikan"]:
            vc = self.get_guild_voice_client(message.guild.id)
            queue = self.get_queue(message.guild.id)
            queue.manual_stopped = True
            queue.clear()
            if vc and (vc.is_playing() or vc.is_paused()):
                vc.stop()
            if vc and vc.channel:
                await update_voice_channel_status(vc.channel.id, None)
            await update_bot_presence(None)
            await message.reply("⏹️ Musik dihentikan. (Ketik `/play` untuk memutar kembali, atau `!leave` agar bot keluar dari voice)")
            return

        # Command prefix !logset / !logoff / !logstatus
        if lower_content.startswith("!logset"):
            if not _has_log_admin_perm(message.author):
                await message.reply("❌ Hanya Admin / pemilik izin `Manage Server` yang dapat mengatur log pesan.")
                return
            target_ch = message.channel_mentions[0] if message.channel_mentions else message.channel
            err = _validate_log_channel(message.guild, target_ch)
            if err:
                await message.reply(err)
                return
            await self.msg_logger.set_config(message.guild.id, target_ch.id, log_edits=True, ignore_bots=True)
            await message.reply(
                f"✅ **Log Hapus & Edit Pesan diaktifkan** di {target_ch.mention}!\n"
                f"• Gunakan `/loghapus status` untuk cek detail atau `/loghapus off` untuk mematikan."
            )
            return

        if lower_content in ["!logoff", "!logdisable"]:
            if not _has_log_admin_perm(message.author):
                await message.reply("❌ Hanya Admin / pemilik izin `Manage Server` yang dapat mematikan log pesan.")
                return
            disabled = await self.msg_logger.disable_config(message.guild.id)
            msg = "⏹️ **Log Hapus Pesan dimatikan** untuk server ini." if disabled else "ℹ️ Log hapus pesan memang belum aktif."
            await message.reply(msg)
            return

        if lower_content == "!logstatus":
            await message.reply(embed=_build_log_status_embed(message.guild, self.msg_logger))
            return

        # Command prefix !mirror / !mirror-list / !mirror-del / !mirror-toggle
        if lower_content == "!mirror-list":
            await message.reply(embed=_build_mirror_list_embed(self, message.guild, self.mirror_manager))
            return

        if lower_content.startswith("!mirror-del ") or lower_content.startswith("!mirror-off "):
            if not _has_log_admin_perm(message.author):
                await message.reply("❌ Hanya Admin / pemilik izin `Manage Server` yang dapat menghapus mirror.")
                return
            arg = content.split(maxsplit=1)[1].lstrip("#")
            if not arg.isdigit():
                await message.reply("❌ Format: `!mirror-del <ID>` (cek ID di `!mirror-list`).")
                return
            mid = int(arg)
            cfg = self.mirror_manager.mirrors_by_id.get(mid)
            if not cfg or (cfg["source_guild_id"] != message.guild.id and cfg["target_guild_id"] != message.guild.id):
                await message.reply(f"❌ Mirror ID `#{mid}` tidak ditemukan di server ini.")
                return
            await self.mirror_manager.remove_mirror(mid)
            await message.reply(f"🗑️ Mirror **#{mid}** berhasil dihapus.")
            return

        if lower_content.startswith("!mirror-toggle "):
            if not _has_log_admin_perm(message.author):
                await message.reply("❌ Hanya Admin / pemilik izin `Manage Server` yang dapat mengubah status mirror.")
                return
            arg = content.split(maxsplit=1)[1].lstrip("#")
            if not arg.isdigit():
                await message.reply("❌ Format: `!mirror-toggle <ID>`.")
                return
            mid = int(arg)
            cfg = self.mirror_manager.mirrors_by_id.get(mid)
            if not cfg or (cfg["source_guild_id"] != message.guild.id and cfg["target_guild_id"] != message.guild.id):
                await message.reply(f"❌ Mirror ID `#{mid}` tidak ditemukan di server ini.")
                return
            new_state = await self.mirror_manager.toggle_mirror(mid)
            state_txt = "🟢 **Diaktifkan kembali**" if new_state else "⏸️ **Dijeda**"
            await message.reply(f"{state_txt} untuk Mirror **#{mid}**.")
            return

        if lower_content == "!mirror" or lower_content.startswith("!mirror "):
            if not _has_log_admin_perm(message.author):
                await message.reply("❌ Hanya Admin / pemilik izin `Manage Server` yang dapat mengatur mirror.")
                return
            parts = content.split()
            src_ch = message.channel_mentions[0] if len(message.channel_mentions) >= 1 else (
                _resolve_mirror_channel(self, None, parts[1]) if len(parts) >= 2 else None
            )
            tgt_ch = message.channel_mentions[1] if len(message.channel_mentions) >= 2 else (
                _resolve_mirror_channel(self, None, parts[2]) if len(parts) >= 3 else None
            )
            if not src_ch or not tgt_ch:
                await message.reply(
                    "ℹ️ Cara pakai:\n"
                    "• `!mirror #channel-sumber #channel-tujuan`\n"
                    "• `!mirror <ID_channel_sumber> <ID_channel_tujuan>` (untuk lintas server)\n"
                    "• `!mirror-list` | `!mirror-toggle <ID>` | `!mirror-del <ID>`"
                )
                return
            err = _validate_mirror_pair(self, message.author, src_ch, tgt_ch)
            if err:
                await message.reply(err)
                return
            try:
                mid = await self.mirror_manager.add_mirror(src_ch, tgt_ch, created_by=message.author.id)
                await message.reply(
                    f"✅ **Channel Mirroring aktif (ID `#{mid}`)**!\n"
                    f"Setiap chat & lampiran di {src_ch.mention} otomatis di-mirror ke {tgt_ch.mention} via Webhook."
                )
            except Exception as e:
                await message.reply(f"❌ Gagal membuat webhook mirror: `{e}`")
            return

        # Command prefix !voicelog (Khusus Admin)
        if lower_content == "!voicelog" or lower_content.startswith("!voicelog "):
            if not _is_strict_admin(message.author):
                await message.reply("❌ Fitur ini khusus untuk **Admin / Pemilik Server**.")
                return
            parts = content.split()
            sub = parts[1].lower() if len(parts) >= 2 else "status"
            if sub in ("status", "cek"):
                await message.reply(embed=_build_voicelog_status_embed(message.guild, self.voice_logger))
            elif sub == "live":
                cfg = self.voice_logger.get_config(message.guild.id)
                if not cfg:
                    await message.reply("⚠️ Belum ada konfigurasi `/voicelog set`.")
                    return
                await self.voice_logger.set_live_panel_enabled(message.guild.id, True)
                msg = await self.voice_logger.refresh_live_panel(self, message.guild.id, force=True)
                if msg:
                    await message.reply(f"📡 Panel **Live Monitor Voice** aktif & diperbarui: {msg.jump_url}")
                else:
                    await message.reply("❌ Gagal mengirim panel Live Monitor (cek izin bot di channel log).")
            elif sub in ("active", "aktif"):
                now = time.time()
                active_rows = [
                    (vcid, uid, joined_at)
                    for (gid, vcid, uid), joined_at in self.voice_logger.active_sessions.items()
                    if gid == message.guild.id
                ]
                if not active_rows:
                    await message.reply("⚪ Tidak ada member yang sedang naik di voice channel terpantau saat ini.")
                    return
                lines = []
                for vcid, uid, joined_at in sorted(active_rows, key=lambda x: x[2]):
                    dur = max(0, int(now - joined_at))
                    lines.append(f"• <@{uid}> di <#{vcid}> — ⏱️ `{format_voice_duration(dur)}` (`{format_hms(dur)}`)")
                embed = styled_embed(
                    title="🟢 Member Sedang Naik Voice Sekarang",
                    description="\n".join(lines[:25]),
                    color=Theme.SUCCESS,
                )
                await message.reply(embed=embed)
            elif sub in ("off", "disable", "mati"):
                disabled = await self.voice_logger.disable_config(message.guild.id)
                await message.reply("⏹️ **Log durasi voice dimatikan.**" if disabled else "ℹ️ Log durasi voice memang belum aktif.")
            elif sub == "lock":
                cfg = self.voice_logger.get_config(message.guild.id)
                if not cfg:
                    await message.reply("⚠️ Belum ada konfigurasi `/voicelog set`.")
                    return
                log_ch = message.guild.get_channel(cfg["log_channel_id"])
                if not isinstance(log_ch, discord.TextChannel):
                    await message.reply("❌ Channel log tidak ditemukan.")
                    return
                await lock_channel_for_admin_only(message.guild, log_ch, actor=message.author)
                await message.reply(f"🔐 Channel {log_ch.mention} berhasil dikunci khusus **Admin & Bot**!")
            else:
                await message.reply(
                    "ℹ️ Gunakan `/voicelog set voice:#nama-voice` untuk setup otomatis channel privat Admin, "
                    "atau `!voicelog status` / `!voicelog active` / `!voicelog lock` / `!voicelog off`."
                )
            return

    # ─── Event Log Hapus & Edit Pesan ─────────────────────────────────
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        await self.msg_logger.handle_raw_message_delete(self, payload)

    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        await self.msg_logger.handle_raw_bulk_message_delete(self, payload)

    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent):
        await self.msg_logger.handle_raw_message_edit(self, payload)

    # ─── Background Tasks ─────────────────────────────────────────────
    @tasks.loop(seconds=60)
    async def reconnect_loop(self):
        """Memastikan bot tetap stay di voice channel jika memang aktif dan ada orang."""
        for guild_id, channel_id in list(self.target_channels.items()):
            guild = self.get_guild(guild_id)
            if not guild:
                self.target_channels.pop(guild_id, None)
                continue

            vc = self.get_guild_voice_client(guild_id)
            if vc and vc.is_connected():
                self.reconnect_attempts[guild_id] = 0
                continue

            channel = guild.get_channel(channel_id)
            if not channel:
                try:
                    channel = await self.fetch_channel(channel_id)
                except Exception:
                    channel = None
            if not channel:
                self.target_channels.pop(guild_id, None)
                asyncio.create_task(database.remove_247_channel(guild_id))
                continue

            # Circuit breaker: hentikan reconnect loop jika 3x berturut-turut gagal
            attempts = self.reconnect_attempts.get(guild_id, 0)
            if attempts >= 3:
                logger.warning(f"⚠️ Auto-reconnect dihentikan untuk '{channel.name}' di '{guild.name}' setelah 3x gagal.")
                self.target_channels.pop(guild_id, None)
                self.reconnect_attempts.pop(guild_id, None)
                continue

            self.reconnect_attempts[guild_id] = attempts + 1

            # Bersihkan voice client zombie di guild jika ada sebelum connect baru
            if guild.voice_client:
                try:
                    await guild.voice_client.disconnect(force=True)
                except Exception:
                    pass
                self.voice_clients_dict.pop(guild_id, None)

            try:
                logger.info(f"🔄 Auto-reconnecting ke '{channel.name}' di '{guild.name}' (Percobaan {attempts + 1}/3)...")
                new_vc = await channel.connect(self_deaf=False, timeout=15.0)
                self.voice_clients_dict[guild_id] = new_vc
                self.connected_since[guild_id] = datetime.now(timezone.utc)
                self.reconnect_attempts[guild_id] = 0
                logger.info(f"✅ Auto-reconnected ke '{channel.name}' di '{guild.name}'")
                queue = self.get_queue(guild_id)
                if queue.autoplay and not queue.manual_stopped and not new_vc.is_playing() and not queue.queue:
                    asyncio.create_task(handle_autoplay(guild_id))
            except discord.ClientException as e:
                if "already connected" in str(e).lower() and guild.voice_client:
                    self.voice_clients_dict[guild_id] = guild.voice_client
                    self.reconnect_attempts[guild_id] = 0
                    logger.info(f"🔄 Auto-reconnect: bot sudah berada di voice channel '{channel.name}'")
                else:
                    logger.error(f"❌ Gagal auto-reconnect ke '{channel.name}': {e}")
            except Exception as e:
                logger.error(f"❌ Gagal auto-reconnect ke '{channel.name}': {e}")

    @tasks.loop(seconds=60)
    async def flush_voice_activity_loop(self):
        """
        Simpan akumulasi waktu voice setiap 60 detik secara berkala.
        - Bot tidak wajib join ke voice channel (dideteksi via gateway).
        - Member sendirian tetap dihitung waktunya.
        - Filter: bukan bot, tidak deaf, dan bukan di channel AFK server.
        """
        entries_to_add = []
        for guild in self.guilds:
            for channel in guild.voice_channels:
                # Abaikan channel AFK server jika ada
                if guild.afk_channel and channel.id == guild.afk_channel.id:
                    continue

                # Filter anggota manusia yang aktif (tidak deaf)
                active_humans = [
                    m for m in channel.members
                    if not m.bot and m.voice and not m.voice.self_deaf and not m.voice.deaf
                ]

                if not active_humans:
                    continue

                for member in active_humans:
                    entries_to_add.append((member.id, guild.id, 60))

        if entries_to_add:
            try:
                await database.add_voice_time_batch(entries_to_add)
            except Exception as e:
                logger.error(f"Gagal mencatat voice activity batch: {e}")

    @tasks.loop(seconds=60)
    async def refresh_voice_live_loop(self):
        """Perbarui panel Live Monitor Voice tiap 60 detik hanya jika ada member aktif di voice."""
        await self.voice_logger.refresh_active_live_panels(self)

    @reconnect_loop.before_loop
    @flush_voice_activity_loop.before_loop
    @refresh_voice_live_loop.before_loop
    async def before_loops(self):
        await self.wait_until_ready()


# ─── Inisialisasi Bot Instance ────────────────────────────────────────
bot = RythmVoiceBot()


async def update_voice_channel_status(channel_id: Optional[int], status: Optional[str]):
    """Update status teks di Voice Channel Discord (Voice Channel Status seperti di bawah nama room)."""
    if not channel_id:
        return
    try:
        from discord.http import Route
        route = Route("PUT", "/channels/{channel_id}/voice-status", channel_id=channel_id)
        truncated_status = status[:500] if status else ""
        await bot.http.request(route, json={"status": truncated_status})
    except Exception as e:
        logger.debug(f"Tidak dapat mengubah voice channel status ({channel_id}): {e}")


async def update_bot_presence(title: Optional[str] = None):
    """Update status kehadiran/aktivitas bot di Discord."""
    try:
        if title:
            activity = discord.Activity(
                type=discord.ActivityType.listening,
                name=title[:128],
            )
        else:
            activity = discord.Activity(
                type=discord.ActivityType.listening,
                name="🎵 /play | 🍅 /pomodoro",
            )
        await bot.change_presence(activity=activity)
    except Exception as e:
        logger.debug(f"Gagal update bot presence: {e}")


# ─── Music Controller UI: Minimalist Single-Row Buttons ──────────────
class MusicControlView(discord.ui.View):
    """
    Tombol interaktif pemutar musik minimalis (1 Baris Ringkas).
    Persistent View: [ ⏭️ Lewati ]  [ ⏹️ Stop ]  [ 📜 Antrean ]  [ 📻 Auto ]
    """

    def __init__(self, guild_id: Optional[int] = None, bot_instance = None):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.bot = bot_instance or bot
        if self.guild_id and self.bot:
            self._sync_states(self.guild_id)

    def _sync_states(self, guild_id: Optional[int] = None):
        """Update label, emoji, dan warna tombol sesuai status pemutar saat ini."""
        gid = guild_id or self.guild_id
        if not gid or not self.bot:
            return
        queue = self.bot.get_queue(gid)

        # 1. Skip Button
        self.btn_skip.emoji = "⏭️"
        self.btn_skip.label = "Lewati"
        self.btn_skip.style = discord.ButtonStyle.secondary

        # 2. Stop Button
        self.btn_stop.emoji = "⏹️"
        self.btn_stop.label = "Stop"
        self.btn_stop.style = discord.ButtonStyle.danger

        # 3. Queue Button
        q_count = len(queue.queue) if queue else 0
        self.btn_queue.emoji = "📜"
        self.btn_queue.label = f"Antrean ({q_count})" if q_count > 0 else "Antrean"
        self.btn_queue.style = discord.ButtonStyle.secondary

        # 4. Shuffle Button
        self.btn_shuffle.emoji = "🔀"
        self.btn_shuffle.label = "Acak"
        self.btn_shuffle.style = discord.ButtonStyle.secondary

        # 5. AutoPlay Button
        is_autoplay = queue.autoplay if queue else False
        self.btn_autoplay.emoji = "📻"
        self.btn_autoplay.label = "Auto: ON" if is_autoplay else "Auto: OFF"
        self.btn_autoplay.style = discord.ButtonStyle.success if is_autoplay else discord.ButtonStyle.secondary

    @discord.ui.button(label="Lewati", emoji="⏭️", style=discord.ButtonStyle.secondary, custom_id="mctrl_skip")
    async def btn_skip(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        guild_id = self.guild_id or interaction.guild_id
        vc = self.bot.get_guild_voice_client(guild_id)
        queue = self.bot.get_queue(guild_id)

        user = interaction.user
        if not user.voice or not user.voice.channel or not vc or not vc.channel or user.voice.channel.id != vc.channel.id:
            ch_name = f"🔊 {vc.channel.name}" if (vc and vc.channel) else "voice channel bot"
            await interaction.followup.send(
                f"❌ Kamu harus berada di voice channel yang sama dengan bot ({ch_name}) untuk melewati lagu!",
                ephemeral=True,
            )
            return

        if not (vc.is_playing() or vc.is_paused()):
            await interaction.followup.send("❌ Tidak ada lagu untuk dilewati!", ephemeral=True)
            return

        queue.force_skip = True
        vc.stop()
        self._sync_states(guild_id)
        try:
            if interaction.message:
                await interaction.message.edit(view=self)
        except Exception:
            pass
        await interaction.followup.send("⏭️ Lagu dilewati!", ephemeral=True)

    @discord.ui.button(label="Stop", emoji="⏹️", style=discord.ButtonStyle.danger, custom_id="mctrl_stop")
    async def btn_stop(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        guild_id = self.guild_id or interaction.guild_id
        vc = self.bot.get_guild_voice_client(guild_id)
        queue = self.bot.get_queue(guild_id)

        user = interaction.user
        if not user.voice or not user.voice.channel or not vc or not vc.channel or user.voice.channel.id != vc.channel.id:
            ch_name = f"🔊 {vc.channel.name}" if (vc and vc.channel) else "voice channel bot"
            await interaction.followup.send(
                f"❌ Kamu harus berada di voice channel yang sama dengan bot ({ch_name}) untuk menghentikan musik!",
                ephemeral=True,
            )
            return

        queue.manual_stopped = True
        queue.clear()
        if vc and (vc.is_playing() or vc.is_paused()):
            vc.stop()

        if vc and vc.channel:
            await update_voice_channel_status(vc.channel.id, None)
        await update_bot_presence(None)

        for child in self.children:
            child.disabled = True

        try:
            if interaction.message:
                await interaction.message.edit(view=self)
            await interaction.followup.send("⏹️ Pemutaran dihentikan.", ephemeral=True)
        except Exception:
            pass

    @discord.ui.button(label="Antrean", emoji="📜", style=discord.ButtonStyle.secondary, custom_id="mctrl_queue")
    async def btn_queue(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        guild_id = self.guild_id or interaction.guild_id
        queue = self.bot.get_queue(guild_id)
        embed = discord.Embed(
            title="📜 Antrean Musik",
            color=Theme.INFO,
        )
        if queue.current:
            embed.add_field(
                name="▶️ Sedang Diputar",
                value=f"**[{queue.current.title[:45]}]({queue.current.webpage_url})**\n⏱️ `{queue.current.duration_str}` — {queue.current.uploader[:30]}",
                inline=False,
            )

        if queue.queue:
            q_lines = []
            for i, s in enumerate(queue.queue[:8], start=1):
                clean_title = s.title[:35] + ("…" if len(s.title) > 35 else "")
                req_mention = s.requester.mention if (s.requester and hasattr(s.requester, "mention")) else "AutoPlay"
                q_lines.append(f"`{i}.` [{clean_title}]({s.webpage_url}) · `{s.duration_str}` — {req_mention}")
            if len(queue.queue) > 8:
                q_lines.append(f"*...dan {len(queue.queue) - 8} lagu lainnya.*")
            add_safe_fields(embed, name="📋 Berikutnya", lines=q_lines, max_chars=950, inline=False)
        else:
            embed.add_field(name="📋 Berikutnya", value="*Antrean kosong.*", inline=False)

        total_songs = len(queue.queue) + (1 if queue.current else 0)
        embed.set_footer(text=f"Total: {total_songs} lagu  •  {Theme.BRAND_NAME}")
        await interaction.followup.send(embed=embed, ephemeral=True)

    @discord.ui.button(label="Acak", emoji="🔀", style=discord.ButtonStyle.secondary, custom_id="mctrl_shuffle")
    async def btn_shuffle(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        guild_id = self.guild_id or interaction.guild_id
        vc = self.bot.get_guild_voice_client(guild_id)
        queue = self.bot.get_queue(guild_id)

        user = interaction.user
        if not user.voice or not user.voice.channel or not vc or not vc.channel or user.voice.channel.id != vc.channel.id:
            ch_name = f"🔊 {vc.channel.name}" if (vc and vc.channel) else "voice channel bot"
            await interaction.followup.send(
                f"❌ Kamu harus berada di voice channel yang sama dengan bot ({ch_name}) untuk mengacak antrean!",
                ephemeral=True,
            )
            return

        if not queue or not queue.queue or len(queue.queue) < 2:
            await interaction.followup.send("❌ Antrean terlalu sedikit untuk diacak! Minimal 2 lagu di antrean.", ephemeral=True)
            return

        random.shuffle(queue.queue)
        self._sync_states(guild_id)
        try:
            if interaction.message:
                await interaction.message.edit(view=self)
        except Exception:
            pass

        lines = []
        for i, s in enumerate(queue.queue[:6], 1):
            clean = s.title[:35] + ("…" if len(s.title) > 35 else "")
            lines.append(f"`{i}.` {clean} · `{s.duration_str}`")
        if len(queue.queue) > 6:
            lines.append(f"*...dan {len(queue.queue) - 6} lagu lainnya.*")

        embed = styled_embed(
            title="🔀 Antrean Berhasil Diacak!",
            description=f"**{len(queue.queue)} lagu** dalam antrean telah diacak urutannya.",
            color=Theme.SUCCESS,
        )
        add_safe_fields(embed, "📋 6 Lagu Berikutnya", lines, max_chars=950)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @discord.ui.button(label="Auto: OFF", emoji="📻", style=discord.ButtonStyle.secondary, custom_id="mctrl_autoplay")
    async def btn_autoplay(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        guild_id = self.guild_id or interaction.guild_id
        vc = self.bot.get_guild_voice_client(guild_id)
        queue = self.bot.get_queue(guild_id)

        user = interaction.user
        if not user.voice or not user.voice.channel or not vc or not vc.channel or user.voice.channel.id != vc.channel.id:
            ch_name = f"🔊 {vc.channel.name}" if (vc and vc.channel) else "voice channel bot"
            await interaction.followup.send(
                f"❌ Kamu harus berada di voice channel yang sama dengan bot ({ch_name}) untuk mengubah AutoPlay!",
                ephemeral=True,
            )
            return

        queue.autoplay = not queue.autoplay
        self._sync_states(guild_id)
        status_text = "diaktifkan 📻 (Putar otomatis 24/7)" if queue.autoplay else "dimatikan ⏹️"

        if queue.autoplay and vc and not vc.is_playing() and not queue.queue:
            asyncio.create_task(handle_autoplay(guild_id))

        try:
            if interaction.message:
                await interaction.message.edit(view=self)
            await interaction.followup.send(f"AutoPlay **{status_text}**", ephemeral=True)
        except Exception:
            pass

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item):
        """Global error handler untuk tombol agar tidak pernah hang / timed out."""
        logger.error(f"Error pada tombol kontrol musik ({getattr(item, 'custom_id', item)}): {error}", exc_info=True)
        try:
            if not interaction.response.is_done():
                await interaction.response.send_message(f"❌ Terjadi kesalahan pada tombol: `{error}`", ephemeral=True)
            else:
                await interaction.followup.send(f"❌ Terjadi kesalahan pada tombol: `{error}`", ephemeral=True)
        except Exception:
            pass



# ─── Music Playback Engine ───────────────────────────────────────────
def play_next_song(guild_id: int, notify_channel: bool = True):
    """Callback pemutar lagu berikutnya dari antrean."""
    vc = bot.get_guild_voice_client(guild_id)
    queue = bot.get_queue(guild_id)

    if not vc or not vc.is_connected():
        return

    song = queue.next_song()
    if not song:
        if getattr(queue, "is_loading_playlist", False):
            # Playlist masih dalam proses load di background, tunggu 1.5s sebelum memutuskan antrean
            bot.loop.call_later(1.5, play_next_song, guild_id, notify_channel)
            return

        # Antrean habis - jika AutoPlay aktif, putar rekomendasi berikutnya
        if queue.autoplay and not queue.manual_stopped:
            asyncio.run_coroutine_threadsafe(handle_autoplay(guild_id), bot.loop)
            return

        if vc.channel:
            asyncio.run_coroutine_threadsafe(
                update_voice_channel_status(vc.channel.id, None), bot.loop
            )
        asyncio.run_coroutine_threadsafe(update_bot_presence(None), bot.loop)

        if queue.text_channel:
            embed = styled_embed(
                title="📭 Antrean Selesai",
                description=(
                    f"{Theme.SEPARATOR_THIN}\n"
                    "Semua lagu dalam antrean telah selesai diputar.\n"
                    "Bot tetap **standby 24/7** di voice channel!\n\n"
                    "💡 *Gunakan `/play`, `/radio`, atau `/aiplaylist` untuk memutar musik lagi.*"
                ),
                color=Theme.IDLE,
            )
            asyncio.run_coroutine_threadsafe(
                queue.text_channel.send(
                    embed=embed,
                    silent=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                ),
                bot.loop,
            )
        return

    try:
        audio_source = create_audio_source(song, filter_key=queue.audio_filter)
        volume_transformer = InterruptableVolumeTransformer(
            audio_source, volume=queue.volume
        )

        def after_callback(error):
            if queue.is_reloading:
                return
            if error:
                logger.error(f"Error saat playback: {error}")
            bot.loop.call_soon_threadsafe(play_next_song, guild_id, True)

        vc.play(volume_transformer, after=after_callback)
        queue.song_start_time = time.time()
        queue.paused_duration = 0.0
        queue.pause_start_time = 0.0

        # Update status teks di bawah nama Voice Channel & bot presence
        if vc.channel:
            status_text = f"{song.title} - {song.uploader}" if song.uploader and song.uploader != "Unknown Artist" else song.title
            asyncio.run_coroutine_threadsafe(
                update_voice_channel_status(vc.channel.id, status_text), bot.loop
            )
        asyncio.run_coroutine_threadsafe(
            update_bot_presence(song.title), bot.loop
        )

        # Kirim embed Now Playing jika notify_channel diizinkan
        if notify_channel and queue.text_channel:
            embed = build_now_playing_embed(
                song=song,
                queue=queue,
                voice_client=vc,
                connected_since=bot.connected_since.get(guild_id),
            )
            view = MusicControlView(guild_id, bot)
            asyncio.run_coroutine_threadsafe(
                queue.text_channel.send(
                    embed=embed,
                    view=view,
                    silent=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                ),
                bot.loop,
            )
    except Exception as e:
        logger.error(f"Gagal memutar lagu: {e}")
        bot.loop.call_soon_threadsafe(play_next_song, guild_id, True)


def apply_audio_filter(guild_id: int, filter_key: str) -> dict:
    """
    Mengaplikasikan audio filter (DSP) secara real-time.
    Jika sedang ada lagu berputar, lagu akan di-hot-reload pada detik yang sama
    menggunakan opsi FFmpeg baru (-ss {elapsed} dan -af "{filter}").
    """
    queue = bot.get_queue(guild_id)
    vc = bot.get_guild_voice_client(guild_id)

    key = filter_key.lower().strip() if filter_key else "reset"
    if key not in AUDIO_FILTERS or key == "reset":
        queue.audio_filter = None
        filter_info = AUDIO_FILTERS["reset"]
    else:
        queue.audio_filter = key
        filter_info = AUDIO_FILTERS[key]

    reloaded = False
    elapsed = 0.0

    if vc and (vc.is_playing() or vc.is_paused()) and queue.current:
        elapsed = queue.get_elapsed_seconds()
        was_paused = vc.is_paused()

        # Tandai agar after_callback tidak memanggil play_next_song saat vc.stop()
        queue.is_reloading = True
        try:
            vc.stop()
        except Exception as e:
            logger.warning(f"Error saat menghentikan vc untuk reload filter: {e}")

        try:
            new_source = create_audio_source(
                queue.current, filter_key=queue.audio_filter, start_time=elapsed
            )
            volume_transformer = InterruptableVolumeTransformer(
                new_source, volume=queue.volume
            )

            def after_callback(error):
                if queue.is_reloading:
                    return
                if error:
                    logger.error(f"Error saat playback setelah reload filter: {error}")
                bot.loop.call_soon_threadsafe(play_next_song, guild_id, True)

            vc.play(volume_transformer, after=after_callback)

            # Perbarui timing tracking agar get_elapsed_seconds() tetap akurat
            now = time.time()
            queue.song_start_time = now - elapsed
            queue.paused_duration = 0.0
            if was_paused:
                vc.pause()
                queue.pause_start_time = now
            else:
                queue.pause_start_time = 0.0

            reloaded = True
        except Exception as e:
            logger.error(f"Gagal hot-reload audio filter: {e}", exc_info=True)
        finally:
            queue.is_reloading = False

    return {
        "key": queue.audio_filter or "reset",
        "name": filter_info["name"],
        "emoji": filter_info["emoji"],
        "desc": filter_info["desc"],
        "reloaded": reloaded,
        "elapsed": elapsed,
        "current_song": queue.current.title if queue.current else None,
    }


async def handle_autoplay(guild_id: int):
    """Mencari dan memutar lagu rekomendasi/genre secara otomatis (AutoPlay 24/7)."""
    vc = bot.get_guild_voice_client(guild_id)
    queue = bot.get_queue(guild_id)

    if not vc or not vc.is_connected() or not queue.autoplay or queue.manual_stopped:
        return
    if vc.is_playing() or vc.is_paused() or queue.queue or queue.current:
        return
    if getattr(queue, "is_handling_autoplay", False):
        return

    queue.is_handling_autoplay = True
    try:
        genre_data = GENRE_PLAYLISTS.get(queue.autoplay_genre) if queue.autoplay_genre else None
        autoplay_mode = getattr(queue, "autoplay_mode", "youtube")

        # ─── 1. YouTube Native Autoplay (Up Next / YouTube Mix — Persis seperti di YouTube) ───
        if not genre_data and autoplay_mode == "youtube" and queue.last_played:
            last_url = getattr(queue.last_played, "webpage_url", "") or getattr(queue.last_played, "url", "")
            seed_vid = queue.extract_video_id(last_url)

            # Jika last_played bukan URL YouTube (misal SoundCloud/Spotify), cari video ID YouTube-nya dulu
            if not seed_vid and queue.last_played.title:
                try:
                    sr = await YTDLSource.search_tracks(queue.last_played.title, max_results=1)
                    if sr and sr[0].get("id"):
                        seed_vid = sr[0]["id"]
                except Exception:
                    pass

            if seed_vid:
                try:
                    related_tracks = await YTDLSource.get_youtube_related_tracks(seed_vid, max_results=15)
                    for t in related_tracks:
                        t_id = t.get("id")
                        t_url = t.get("url") or (f"https://www.youtube.com/watch?v={t_id}" if t_id else None)
                        t_title = t.get("title", "")
                        if not t_url or not t_id:
                            continue

                        # Hindari jika video ID sama dengan seed, atau lagu sudah pernah diputar, atau judul mirip
                        if (
                            t_id == seed_vid
                            or queue.is_already_played(url=t_url, video_id=t_id, title=t_title)
                        ):
                            continue

                        logger.info(f"▶️ YouTube Native Autoplay menemukan lagu: '{t_title}' ({t_url})")
                        yt_song = await YTDLSource.get_song(
                            t_url,
                            requester=bot.user,
                            ai_context={
                                "theme": "YouTube Autoplay",
                                "reason": f"Rekomendasi otomatis YouTube dari '{queue.last_played.title[:35]}'",
                            },
                        )
                        if yt_song:
                            # Pastikan hasil get_song bukan lagu yang sama
                            if queue.is_already_played(url=yt_song.webpage_url, title=yt_song.title):
                                continue
                            queue.add(yt_song)
                            if not vc.is_playing() and not vc.is_paused():
                                play_next_song(guild_id)
                            return
                except Exception as yt_err:
                    logger.warning(f"YouTube Mix Autoplay error (fallback to search/AI): {yt_err}")

        # ─── 2. AI Context AutoPlay (Analisis Beberapa Lagu Terakhir via Gemini AI) ───
        if not genre_data and autoplay_mode == "ai":
            history_to_analyze = queue.recent_history[-5:] if queue.recent_history else ([queue.last_played] if queue.last_played else [])
            if history_to_analyze:
                try:
                    played_titles = [s.title for s in queue.recent_history if s and s.title]
                    if queue.last_played and queue.last_played.title:
                        played_titles.append(queue.last_played.title)
                    ai_rec = await recommend_next_song(history_to_analyze, played_titles=played_titles)
                    if ai_rec and ai_rec.get("title") and ai_rec.get("artist"):
                        candidates = [ai_rec]
                        if "alternatives" in ai_rec and isinstance(ai_rec["alternatives"], list):
                            candidates.extend(ai_rec["alternatives"])

                        for cand in candidates:
                            c_title = cand.get("title")
                            c_artist = cand.get("artist")
                            if not c_title or not c_artist:
                                continue
                            if queue.is_already_played(title=f"{c_artist} - {c_title}"):
                                continue

                            search_str = f"{c_artist} {c_title}".strip()
                            logger.info(f"🤖 AI AutoPlay mencoba rekomendasi: '{search_str}'")
                            ai_song = await YTDLSource.get_song(
                                search_str,
                                requester=bot.user,
                                ai_context={
                                    "theme": ai_rec.get("theme", "Rekomendasi AI"),
                                    "reason": ai_rec.get("reason", "Melanjutkan vibe lagu sebelumnya."),
                                },
                            )
                            if ai_song and not queue.is_already_played(url=ai_song.webpage_url, title=ai_song.title):
                                queue.add(ai_song)
                                if not vc.is_playing() and not vc.is_paused():
                                    play_next_song(guild_id)
                                return
                except Exception as e:
                    logger.warning(f"AI AutoPlay context error (fallback to search): {e}")

        # ─── 3. Fallback / Genre Radio AutoPlay ───
        if genre_data:
            query = random.choice(genre_data["queries"])
            logger.info(f"📻 AutoPlay Radio [{genre_data['name']}] mencari lagu: '{query}'")
        elif queue.last_played and queue.last_played.title:
            title = queue.last_played.title
            clean_title = re.sub(r"[\(\[\{].*?[\)\]\}]", "", title).strip()
            uploader = queue.last_played.uploader or ""
            if " - " in clean_title:
                artist_part = clean_title.split(" - ")[0].strip()
                query = f"{artist_part} popular songs mix"
            elif uploader and uploader.lower() not in ["unknown artist", "youtube", "unknown"]:
                query = f"{uploader} top hits mix"
            else:
                query = f"{clean_title} songs mix"
            logger.info(f"📻 AutoPlay rekomendasi mencari lagu: '{query}'")
        else:
            query = "top billboard hits songs playlist"
            logger.info(f"📻 AutoPlay default mencari lagu: '{query}'")

        try:
            tracks = await YTDLSource.search_tracks(query, max_results=10)
            selected_track = None
            for t in tracks:
                w_url = t.get("webpage_url") or t.get("url")
                t_id = t.get("id")
                t_title = t.get("title", "")
                if not queue.is_already_played(url=w_url, video_id=t_id, title=t_title):
                    selected_track = t
                    break

            if not selected_track:
                # Jika semua lagu dari artis tsb sudah diputar, fallback ke lagu hits global
                backup_tracks = await YTDLSource.search_tracks("top billboard hits playlist mix", max_results=10)
                for t in backup_tracks:
                    w_url = t.get("webpage_url") or t.get("url")
                    t_id = t.get("id")
                    t_title = t.get("title", "")
                    if not queue.is_already_played(url=w_url, video_id=t_id, title=t_title):
                        selected_track = t
                        break

            if selected_track:
                target_url = selected_track.get("webpage_url") or selected_track.get("url")
                song = await YTDLSource.get_song(target_url, requester=bot.user)
                if song and not queue.is_already_played(url=song.webpage_url, title=song.title):
                    queue.add(song)
                    if not vc.is_playing() and not vc.is_paused():
                        play_next_song(guild_id)
        except Exception as e:
            logger.error(f"Error pada handle_autoplay: {e}", exc_info=True)
    finally:
        queue.is_handling_autoplay = False


async def apply_genre_playlist(
    guild_id: int,
    channel: discord.TextChannel,
    user: discord.Member,
    genre_key: str,
    interaction: Optional[discord.Interaction] = None,
):
    """Menerapkan genre radio & mengisi lagu awal dari genre tersebut."""
    queue = bot.get_queue(guild_id)
    vc = bot.get_guild_voice_client(guild_id)

    if genre_key == "off":
        queue.autoplay_genre = None
        embed = styled_embed(
            title="⏹️ Radio Dinonaktifkan",
            description="Mode Radio Genre dimatikan.\nAutoPlay kembali ke **rekomendasi AI** berdasarkan lagu terakhir.",
            color=Theme.IDLE,
            footer_text="/radio untuk memilih genre lagi",
        )
        if interaction:
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed)
            else:
                await interaction.response.send_message(embed=embed)
        return

    if genre_key not in GENRE_PLAYLISTS:
        msg = f"❌ Genre `{genre_key}` tidak ditemukan!"
        if interaction:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        return

    genre = GENRE_PLAYLISTS[genre_key]
    queue.autoplay_genre = genre_key
    queue.autoplay = True
    queue.manual_stopped = False
    queue.text_channel = channel

    # Ambil lagu untuk genre ini
    query = random.choice(genre["queries"])
    tracks = await YTDLSource.search_tracks(query, max_results=5)

    loaded_songs = []
    if tracks:
        for t in tracks:
            w_url = t.get("webpage_url") or t.get("url")
            if w_url:
                s = await YTDLSource.get_song(w_url, requester=user)
                if s:
                    queue.add(s)
                    loaded_songs.append(s)

    # Putar sekarang jika bot belum play musik
    if vc and not vc.is_playing() and not vc.is_paused():
        play_next_song(guild_id)

    embed = discord.Embed(
        title="",
        description=(
            f"### 📻 Radio Aktif: {genre['emoji']} {genre['name']}\n"
            f"{Theme.SEPARATOR_THIN}\n"
            f"*{genre['desc']}*\n\n"
            f"✅ Menambahkan **{len(loaded_songs)} lagu** ke antrean!\n"
            f"🎶 Bot akan terus memutar lagu **{genre['name']}** non-stop 24/7."
        ),
        color=Theme.RADIO,
    )
    if loaded_songs:
        song_list_text = "\n".join(
            [f"`{i+1}.` [{s.title[:45]}]({s.webpage_url}) · `{s.duration_str}`" for i, s in enumerate(loaded_songs[:5])]
        )
        embed.add_field(name="🎶 Playlist Awal", value=song_list_text, inline=False)

    embed.set_footer(text=f"Radio {genre['name']}  ·  /radio untuk ganti genre  •  {Theme.BRAND_NAME}")

    if interaction:
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed)
        else:
            await interaction.response.send_message(embed=embed)
    else:
        await channel.send(embed=embed)


async def ensure_voice_connection(interaction: discord.Interaction) -> Optional[discord.VoiceClient]:
    """Helper untuk memastikan bot dan user berada di voice channel."""
    if not interaction.user.voice or not interaction.user.voice.channel:
        msg = "❌ Kamu harus masuk ke voice channel terlebih dahulu!"
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
        return None

    user_channel = interaction.user.voice.channel
    guild = interaction.guild
    guild_id = guild.id

    # 1. Cari voice client yang ada (cek internal cache bot dan state discord)
    vc = bot.get_guild_voice_client(guild_id)
    if not vc and guild.voice_client:
        if guild.voice_client.is_connected():
            vc = guild.voice_client
            bot.voice_clients_dict[guild_id] = vc
            if guild_id not in bot.connected_since:
                bot.connected_since[guild_id] = datetime.now(timezone.utc)

    # 2. Jika voice client sudah ada dan terhubung aktif
    if vc and vc.is_connected() and vc.channel:
        if vc.channel.id != user_channel.id:
            msg = f"❌ Bot sedang aktif di voice channel **🔊 {vc.channel.name}**! Kamu harus berada di voice channel yang sama untuk memutar atau menambahkan lagu."
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
            return None
        bot.reconnect_attempts[guild_id] = 0
        return vc
    else:
        # 3. Bersihkan voice client zombie di guild jika ada sebelum connect baru
        if guild.voice_client:
            try:
                await guild.voice_client.disconnect(force=True)
            except Exception:
                pass
            bot.voice_clients_dict.pop(guild_id, None)

        # 4. Hubungkan ke voice channel
        try:
            vc = await user_channel.connect(self_deaf=False, timeout=20.0)
            bot.voice_clients_dict[guild_id] = vc
            bot.target_channels[guild_id] = user_channel.id
            bot.connected_since[guild_id] = datetime.now(timezone.utc)
            bot.reconnect_attempts[guild_id] = 0
            asyncio.create_task(database.save_247_channel(guild_id, user_channel.id))
        except discord.ClientException as e:
            # Antisipasi race condition: jika discord menganggap bot sudah terkoneksi
            if "already connected" in str(e).lower() and guild.voice_client:
                vc = guild.voice_client
                bot.voice_clients_dict[guild_id] = vc
                bot.target_channels[guild_id] = user_channel.id
                bot.reconnect_attempts[guild_id] = 0
                asyncio.create_task(database.save_247_channel(guild_id, user_channel.id))
                if guild_id not in bot.connected_since:
                    bot.connected_since[guild_id] = datetime.now(timezone.utc)
                if vc.channel and vc.channel.id != user_channel.id:
                    msg = f"❌ Bot sedang aktif di voice channel **🔊 {vc.channel.name}**! Kamu harus berada di voice channel yang sama untuk memutar lagu."
                    if interaction.response.is_done():
                        await interaction.followup.send(msg, ephemeral=True)
                    else:
                        await interaction.response.send_message(msg, ephemeral=True)
                    return None
            else:
                logger.error(f"Gagal bergabung ke voice channel: {e}", exc_info=True)
                msg = f"❌ Gagal bergabung ke voice channel: `{e}`"
                if interaction.response.is_done():
                    await interaction.followup.send(msg, ephemeral=True)
                else:
                    await interaction.response.send_message(msg, ephemeral=True)
                return None
        except Exception as e:
            logger.error(f"Gagal bergabung ke voice channel: {e}", exc_info=True)
            msg = f"❌ Gagal bergabung ke voice channel: `{e}`"
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
            return None

    # Otomatis optimasi Bitrate Voice Channel ke kualitas tertinggi server jika punya izin
    try:
        max_bitrate = interaction.guild.bitrate_limit
        if user_channel.bitrate < max_bitrate and user_channel.permissions_for(interaction.guild.me).manage_channels:
            await user_channel.edit(bitrate=max_bitrate)
            logger.info(f"🔊 Bitrate {user_channel.name} ditingkatkan otomatis ke {max_bitrate // 1000} kbps")
    except Exception as e:
        logger.debug(f"Tidak dapat mengubah bitrate otomatis: {e}")

    return vc


async def check_same_voice_channel(
    interaction: discord.Interaction,
    require_playing: bool = False,
) -> Optional[discord.VoiceClient]:
    """
    Validasi ketat agar perintah musik hanya bisa dijalankan oleh member
    yang berada di 1 voice channel yang sama dengan bot.
    """
    user = interaction.user
    if not user.voice or not user.voice.channel:
        msg = "❌ Kamu harus masuk ke voice channel terlebih dahulu!"
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
        return None

    guild = interaction.guild
    if not guild:
        return None

    vc = bot.get_guild_voice_client(guild.id)
    if not vc or not vc.is_connected() or not vc.channel:
        msg = "❌ Bot tidak sedang berada di voice channel mana pun!"
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
        return None

    if user.voice.channel.id != vc.channel.id:
        msg = f"❌ Kamu harus berada di voice channel yang sama dengan bot (**🔊 {vc.channel.name}**) untuk menggunakan perintah ini!"
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
        return None

    if require_playing and not (vc.is_playing() or vc.is_paused()):
        msg = "❌ Tidak ada musik yang sedang diputar!"
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
        return None

    return vc


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    """Global handler agar slash command tidak hang di 'thinking...' jika ada error tak terduga."""
    logger.error(f"Unhandled slash command error: {error}", exc_info=error)
    msg = f"❌ Terjadi kesalahan saat menjalankan perintah: `{error}`"
    try:
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except Exception:
        pass


# ─── Slash Commands: Music ───────────────────────────────────────────
@bot.tree.command(name="play", description="🎵 Putar lagu dari YouTube (judul atau link)")
@app_commands.describe(query="Judul lagu, nama artis, atau URL YouTube")
async def cmd_play(interaction: discord.Interaction, query: str):
    await interaction.response.defer()

    try:
        vc = await ensure_voice_connection(interaction)
        if not vc:
            return

        guild_id = interaction.guild.id
        queue = bot.get_queue(guild_id)
        queue.text_channel = interaction.channel

        # Cek jika input merupakan URL Playlist (YouTube / SoundCloud)
        if is_playlist_url(query):
            playlist_data = await YTDLSource.extract_playlist(query, max_songs=40)
            if playlist_data and playlist_data.get("entries"):
                entries = playlist_data["entries"]
                pl_title = playlist_data.get("title", "Playlist")
                
                # Resolusikan lagu pertama segera agar pemutaran langsung mulai
                first_entry = entries[0]
                first_target = first_entry.get("url") or first_entry.get("title")
                first_song = await YTDLSource.get_song(first_target, interaction.user)
                if first_song:
                    queue.add(first_song)
                    if not vc.is_playing() and not vc.is_paused():
                        play_next_song(guild_id, notify_channel=False)

                # Antrekan lagu berikutnya dari playlist
                queued_count = 1 if first_song else 0
                for entry in entries[1:]:
                    entry_title = entry.get("title") or "Unknown Title"
                    entry_url = entry.get("url") or ""
                    if not entry_url.startswith("http"):
                        entry_url = f"https://www.youtube.com/watch?v={entry.get('id', '')}"
                    dur_raw = entry.get("duration")
                    dur_int = int(float(dur_raw)) if dur_raw is not None else None
                    pl_song = Song(
                        title=entry_title,
                        url=entry_url,
                        webpage_url=entry_url,
                        duration=dur_int,
                        thumbnail=entry.get("thumbnail"),
                        uploader=entry.get("uploader") or playlist_data.get("uploader", "YouTube"),
                        requester=interaction.user,
                        source_provider="youtube",
                    )
                    queue.add(pl_song)
                    queued_count += 1

                embed = discord.Embed(
                    title="📑 Playlist Berhasil Ditambahkan!",
                    description=(
                        f"**[{pl_title}]({query})**\n\n"
                        f"• 🎵 Jumlah Lagu Ditambahkan: **{queued_count} lagu**\n"
                        f"• 📍 Total Antrean Saat Ini: **{len(queue.queue) + (1 if queue.current else 0)} lagu**\n"
                        f"• 👤 Diminta oleh: {interaction.user.mention}"
                    ),
                    color=Theme.QUEUED,
                )
                embed.set_footer(text=f"Auto-queued via Playlist Mode  •  {Theme.BRAND_NAME}")
                await interaction.followup.send(embed=embed, silent=True)
                return

        song = await YTDLSource.get_song(query, interaction.user)
        if not song:
            embed = styled_embed(
                title="❌ Lagu Tidak Ditemukan",
                description=f"Tidak dapat menemukan lagu untuk:\n> `{query}`\n\n💡 *Coba gunakan judul yang lebih spesifik atau URL langsung.*",
                color=Theme.ERROR,
            )
            await interaction.followup.send(embed=embed)
            return

        queue.add(song)

        if not vc.is_playing() and not vc.is_paused():
            play_next_song(guild_id, notify_channel=False)
            embed = build_now_playing_embed(
                song=song,
                queue=queue,
                voice_client=vc,
                connected_since=bot.connected_since.get(guild_id),
            )
            view = MusicControlView(guild_id, bot)
            await interaction.followup.send(
                embed=embed,
                view=view,
                silent=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        else:
            embed = discord.Embed(
                title="📥 Ditambahkan ke Antrean",
                description=(
                    f"**[{song.title}]({song.webpage_url})**\n"
                    f"👤 {song.uploader} · ⏱️ `{song.duration_str}`\n\n"
                    f"📍 Posisi: **#{len(queue.queue)}** dalam antrean"
                ),
                color=Theme.QUEUED,
            )
            if song.thumbnail:
                embed.set_thumbnail(url=song.thumbnail)
            embed.set_footer(text=Theme.BRAND_NAME)
            await interaction.followup.send(
                embed=embed,
                silent=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
    except Exception as e:
        logger.error(f"Error pada cmd_play: {e}", exc_info=True)
        await interaction.followup.send(f"❌ Terjadi kesalahan saat memproses lagu: `{e}`")


@bot.tree.command(name="search", description="🔍 Cari 5 pilihan lagu teratas dan pilih via tombol reaksi / dropdown")
@app_commands.describe(query="Judul lagu atau artis yang dicari")
async def cmd_search(interaction: discord.Interaction, query: str):
    await interaction.response.defer()

    try:
        vc = await ensure_voice_connection(interaction)
        if not vc:
            return

        tracks = await YTDLSource.search_tracks(query, max_results=5)
        if not tracks:
            embed = styled_embed(
                title="❌ Lagu Tidak Ditemukan",
                description=f"Tidak ditemukan hasil pencarian untuk:\n> `{query}`\n\n💡 *Coba gunakan kata kunci atau judul yang lebih spesifik.*",
                color=Theme.ERROR,
            )
            await interaction.followup.send(embed=embed)
            return

        guild_id = interaction.guild.id
        queue = bot.get_queue(guild_id)
        queue.text_channel = interaction.channel

        async def on_song_selected(inter: discord.Interaction, song: Song, view: SearchSelectView):
            queue.add(song)
            if not vc.is_playing() and not vc.is_paused():
                play_next_song(guild_id, notify_channel=False)
                embed = build_now_playing_embed(
                    song=song,
                    queue=queue,
                    voice_client=vc,
                    connected_since=bot.connected_since.get(guild_id),
                )
                control_view = MusicControlView(guild_id, bot)
                if inter.response.is_done():
                    await inter.edit_original_response(content=None, embed=embed, view=control_view)
                else:
                    await inter.response.edit_message(content=None, embed=embed, view=control_view)
            else:
                embed = discord.Embed(
                    title="📥 Ditambahkan ke Antrean",
                    description=(
                        f"**[{song.title}]({song.webpage_url})**\n"
                        f"👤 {song.uploader} · ⏱️ `{song.duration_str}`\n\n"
                        f"📍 Posisi: **#{len(queue.queue)}** dalam antrean"
                    ),
                    color=Theme.QUEUED,
                )
                if song.thumbnail:
                    embed.set_thumbnail(url=song.thumbnail)
                embed.set_footer(text=Theme.BRAND_NAME)
                if inter.response.is_done():
                    await inter.edit_original_response(content=None, embed=embed, view=None)
                else:
                    await inter.response.edit_message(content=None, embed=embed, view=None)

        view = SearchSelectView(tracks, interaction.user, on_song_selected)

        # Susun daftar 5 hasil pencarian secara rapi
        number_emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣"]
        lines = []
        for idx, track in enumerate(tracks[:5]):
            emoji = number_emojis[idx] if idx < len(number_emojis) else f"`{idx+1}.`"
            title = track.get("title", f"Track {idx+1}")
            uploader = track.get("uploader", "Unknown Artist")
            dur = format_duration(track.get("duration"))
            url = track.get("webpage_url") or track.get("url")

            if url and url.startswith("http"):
                lines.append(f"{emoji} **[{title}]({url})**\n> 👤 `{uploader}` · ⏱️ `{dur}`")
            else:
                lines.append(f"{emoji} **{title}**\n> 👤 `{uploader}` · ⏱️ `{dur}`")

        embed = discord.Embed(
            title="🔍 Hasil Pencarian Musik",
            description=(
                f"Menampilkan **{len(lines)} hasil teratas** untuk:\n> 🔎 `{query}`\n\n"
                + "\n\n".join(lines)
                + f"\n\n{Theme.SEPARATOR_THIN}\n"
                + "👉 **Pilih lagu dengan menekan tombol angka (1-5) atau gunakan dropdown:**"
            ),
            color=Theme.PLAYING,
        )
        if tracks and tracks[0].get("thumbnail"):
            embed.set_thumbnail(url=tracks[0].get("thumbnail"))
        embed.set_footer(text=f"{Theme.BRAND_NAME} • Klik ❌ Batal untuk membatalkan")

        msg = await interaction.followup.send(embed=embed, view=view)
        view.message = msg
    except Exception as e:
        logger.error(f"Error pada cmd_search: {e}", exc_info=True)
        await interaction.followup.send(f"❌ Terjadi kesalahan saat mencari lagu: `{e}`")


@bot.tree.command(name="skip", description="⏭️ Lewati lagu yang sedang diputar")
async def cmd_skip(interaction: discord.Interaction):
    vc = await check_same_voice_channel(interaction, require_playing=True)
    if not vc:
        return

    guild_id = interaction.guild.id
    queue = bot.get_queue(guild_id)

    # Force skip bypassing loop
    queue.force_skip = True
    vc.stop()
    await interaction.response.send_message("⏭️ Lagu dilewati!")


@bot.tree.command(name="pause", description="⏸️ Jeda lagu yang sedang diputar")
async def cmd_pause(interaction: discord.Interaction):
    vc = await check_same_voice_channel(interaction, require_playing=True)
    if not vc:
        return

    queue = bot.get_queue(interaction.guild.id)
    if vc.is_playing():
        vc.pause()
        if queue and not queue.pause_start_time:
            queue.pause_start_time = time.time()
        await interaction.response.send_message("⏸️ Musik dijeda.")
    else:
        await interaction.response.send_message("❌ Musik sudah dalam keadaan dijeda!", ephemeral=True)


@bot.tree.command(name="resume", description="▶️ Lanjutkan lagu yang dijeda")
async def cmd_resume(interaction: discord.Interaction):
    vc = await check_same_voice_channel(interaction)
    if not vc:
        return

    queue = bot.get_queue(interaction.guild.id)
    if vc.is_paused():
        vc.resume()
        if queue and queue.pause_start_time > 0:
            queue.paused_duration += time.time() - queue.pause_start_time
            queue.pause_start_time = 0.0
        await interaction.response.send_message("▶️ Musik dilanjutkan.")
    else:
        await interaction.response.send_message("❌ Musik tidak sedang dijeda!", ephemeral=True)


@bot.tree.command(name="stop", description="⏹️ Hentikan musik dan kosongkan antrean")
async def cmd_stop(interaction: discord.Interaction):
    vc = await check_same_voice_channel(interaction)
    if not vc:
        return

    guild_id = interaction.guild.id
    queue = bot.get_queue(guild_id)

    queue.manual_stopped = True
    queue.clear()
    if vc.is_playing() or vc.is_paused():
        vc.stop()

    if vc.channel:
        await update_voice_channel_status(vc.channel.id, None)
    await update_bot_presence(None)

    await interaction.response.send_message("⏹️ Musik dihentikan dan antrean dikosongkan.")


@bot.tree.command(name="remove", description="🗑️ Hapus lagu tertentu dari antrean berdasarkan nomor urut")
@app_commands.describe(nomor="Nomor urut lagu dalam antrean (cek nomornya di /queue)")
async def cmd_remove(interaction: discord.Interaction, nomor: int):
    vc = await check_same_voice_channel(interaction)
    if not vc:
        return

    queue = bot.get_queue(interaction.guild.id)
    if not queue.queue:
        await interaction.response.send_message("❌ Antrean musik sedang kosong!", ephemeral=True)
        return

    if nomor < 1 or nomor > len(queue.queue):
        await interaction.response.send_message(
            f"❌ Nomor lagu tidak valid! Masukkan angka antara **1** sampai **{len(queue.queue)}**.",
            ephemeral=True,
        )
        return

    removed_song = queue.queue.pop(nomor - 1)
    await interaction.response.send_message(
        f"🗑️ Berhasil menghapus lagu **[{removed_song.title}]({removed_song.webpage_url})** dari antrean."
    )


@bot.tree.command(name="clear", description="🧹 Kosongkan seluruh daftar antrean lagu")
async def cmd_clear(interaction: discord.Interaction):
    vc = await check_same_voice_channel(interaction)
    if not vc:
        return

    queue = bot.get_queue(interaction.guild.id)
    count = len(queue.queue)
    if count == 0:
        await interaction.response.send_message("📭 Antrean musik memang sudah kosong!", ephemeral=True)
        return

    queue.queue.clear()
    await interaction.response.send_message(f"🧹 Berhasil menghapus seluruh antrean (**{count} lagu**).")


@bot.tree.command(name="reset", description="🔄 Reset seluruh pengaturan musik (antrean, filter audio, loop, & riwayat)")
async def cmd_reset(interaction: discord.Interaction):
    vc = await check_same_voice_channel(interaction)
    if not vc:
        return

    queue = bot.get_queue(interaction.guild.id)
    if vc and (vc.is_playing() or vc.is_paused()):
        vc.stop()
    queue.reset()

    embed = styled_embed(
        title="🔄 Pengaturan Musik Direset",
        description=(
            f"{Theme.SEPARATOR_THIN}\n"
            "Seluruh pengaturan pemutar berhasil dikembalikan ke kondisi awal:\n\n"
            "• **Antrean & Riwayat Lagu**: Dibersihkan 🧹\n"
            "• **Filter Audio (DSP)**: Normal / Reset ✨\n"
            "• **Mode Looping**: Dimatikan ⏹️\n"
            "• **AutoPlay 24/7**: Aktif (`YouTube Mix ▶️`)\n"
            "• **Genre Radio**: Bebas (Tanpa filter genre)\n\n"
            "💡 *Gunakan `/play` untuk memutar lagu baru!*"
        ),
        color=Theme.SUCCESS,
    )
    await interaction.response.send_message(embed=embed)


def build_queue_embed(guild_id: int) -> discord.Embed:
    """Membuat embed representasi antrean lagu saat ini."""
    queue = bot.get_queue(guild_id)

    total_dur = sum(s.duration or 0 for s in queue.queue) + (queue.current.duration or 0 if queue.current else 0)
    total_dur_str = format_duration(total_dur) if total_dur > 0 else "N/A"

    desc_parts = []
    if queue.autoplay_genre and queue.autoplay_genre in GENRE_PLAYLISTS:
        g = GENRE_PLAYLISTS[queue.autoplay_genre]
        desc_parts.append(f"📻 **Radio:** {g['emoji']} **{g['name']}**")
    desc_parts.append(Theme.SEPARATOR_THIN)

    embed = discord.Embed(
        title="📜 Antrean Musik",
        description="\n".join(desc_parts),
        color=Theme.INFO,
    )

    if queue.current:
        embed.add_field(
            name="▶️ Sedang Diputar",
            value=(
                f"**[{queue.current.title}]({queue.current.webpage_url})**\n"
                f"👤 {queue.current.uploader} · ⏱️ `{queue.current.duration_str}`"
            ),
            inline=False,
        )

    if queue.queue:
        queue_lines = []
        for i, song in enumerate(queue.queue[:10], start=1):
            clean_title = song.title[:35] + ("…" if len(song.title) > 35 else "")
            req_mention = song.requester.mention if (song.requester and hasattr(song.requester, "mention")) else "AutoPlay"
            queue_lines.append(f"`{i}.` [{clean_title}]({song.webpage_url}) · `{song.duration_str}` — {req_mention}")
        if len(queue.queue) > 10:
            queue_lines.append(f"*...dan {len(queue.queue) - 10} lagu lainnya.*")
        add_safe_fields(embed, name="📋 Berikutnya", lines=queue_lines, max_chars=950, inline=False)
    else:
        embed.add_field(name="📋 Berikutnya", value="*Antrean kosong — AutoPlay akan memilih lagu otomatis.*", inline=False)

    total_songs = len(queue.queue) + (1 if queue.current else 0)
    loop_str = "🔁 On" if queue.is_looping else "➡️ Off"
    auto_str = "📻 On" if queue.autoplay else "⏹️ Off"
    status_line = f"`{total_songs} lagu` · ⏱️ `{total_dur_str}` · Loop: {loop_str} · AutoPlay: {auto_str}"
    embed.add_field(name="", value=status_line, inline=False)
    embed.set_footer(text=Theme.BRAND_NAME)
    return embed


class QueueControlView(discord.ui.View):
    """View kontrol interaktif untuk antrean musik (/queue) dengan tombol Acak dan Refresh."""

    def __init__(self, guild_id: int):
        super().__init__(timeout=180)
        self.guild_id = guild_id

    @discord.ui.button(label="Acak Antrean", emoji="🔀", style=discord.ButtonStyle.secondary)
    async def btn_shuffle_queue(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc = await check_same_voice_channel(interaction)
        if not vc:
            return

        queue = bot.get_queue(self.guild_id)
        if not queue.queue or len(queue.queue) < 2:
            await interaction.response.send_message("❌ Antrean terlalu sedikit untuk diacak! Minimal 2 lagu.", ephemeral=True)
            return

        random.shuffle(queue.queue)
        new_embed = build_queue_embed(self.guild_id)
        await interaction.response.edit_message(embed=new_embed, view=self)
        await interaction.followup.send("🔀 Antrean musik berhasil diacak!", ephemeral=True)

    @discord.ui.button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary)
    async def btn_refresh_queue(self, interaction: discord.Interaction, button: discord.ui.Button):
        new_embed = build_queue_embed(self.guild_id)
        await interaction.response.edit_message(embed=new_embed, view=self)


@bot.tree.command(name="queue", description="📜 Lihat daftar antrean lagu")
async def cmd_queue(interaction: discord.Interaction):
    queue = bot.get_queue(interaction.guild.id)

    if not queue.current and not queue.queue:
        await interaction.response.send_message("📭 Antrean musik sedang kosong!", ephemeral=True)
        return

    embed = build_queue_embed(interaction.guild.id)
    view = QueueControlView(interaction.guild.id)
    await interaction.response.send_message(embed=embed, view=view)


@bot.tree.command(name="nowplaying", description="🎧 Info lagu yang sedang berputar")
async def cmd_nowplaying(interaction: discord.Interaction):
    queue = bot.get_queue(interaction.guild.id)
    if not queue.current:
        await interaction.response.send_message("❌ Tidak ada lagu yang sedang diputar!", ephemeral=True)
        return

    embed = build_now_playing_embed(
        song=queue.current,
        queue=queue,
        voice_client=bot.get_guild_voice_client(interaction.guild.id),
        connected_since=bot.connected_since.get(interaction.guild.id),
    )
    view = MusicControlView(interaction.guild.id, bot)
    await interaction.response.send_message(
        embed=embed,
        view=view,
        silent=True,
        allowed_mentions=discord.AllowedMentions.none(),
    )


@bot.tree.command(name="lyrics", description="📜 Cari lirik lagu yang sedang diputar atau cari judul tertentu")
@app_commands.describe(judul="Judul lagu yang ingin dicari (kosongkan untuk lirik lagu yang sedang diputar)")
async def cmd_lyrics(interaction: discord.Interaction, judul: Optional[str] = None):
    await interaction.response.defer()
    guild_id = interaction.guild.id
    queue = bot.get_queue(guild_id)

    if judul:
        search_title = judul
        search_artist = ""
        thumb = None
    else:
        if not queue.current:
            await interaction.followup.send("❌ Tidak ada lagu yang sedang diputar! Masukkan judul lagu yang dicari: `/lyrics judul:...`")
            return
        search_title = queue.current.title
        search_artist = queue.current.uploader
        thumb = queue.current.thumbnail

    lyrics_data = await get_lyrics(search_title, search_artist)

    if not lyrics_data or not lyrics_data.get("lyrics"):
        embed = styled_embed(
            title="❌ Lirik Tidak Ditemukan",
            description=(
                f"Tidak dapat menemukan lirik untuk lagu **{search_title}**.\n\n"
                "💡 *Tips: Coba cari dengan format nama artis dan judul lagu, misal: `/lyrics judul: Tulus Hati-Hati di Jalan`*"
            ),
            color=Theme.ERROR,
        )
        await interaction.followup.send(embed=embed)
        return

    pages = chunk_lyrics(lyrics_data["lyrics"], max_chars=1800)
    view = LyricsPaginationView(
        pages=pages,
        title=lyrics_data["title"],
        artist=lyrics_data["artist"],
        source=lyrics_data["source"],
        requester=interaction.user,
        thumbnail=thumb,
    )
    await interaction.followup.send(embed=view.build_embed(), view=view)


@bot.tree.command(name="volume", description="🔊 Atur volume musik (1 - 100%)")
@app_commands.describe(persen="Persentase volume (1 - 100)")
async def cmd_volume(interaction: discord.Interaction, persen: int):
    vc = await check_same_voice_channel(interaction)
    if not vc:
        return

    persen = max(1, min(100, persen))
    queue = bot.get_queue(interaction.guild.id)
    queue.volume = persen / 100.0

    if vc.source and isinstance(vc.source, discord.PCMVolumeTransformer):
        vc.source.volume = queue.volume

    await interaction.response.send_message(f"🔊 Volume diatur ke **{persen}%**")


@bot.tree.command(name="loop", description="🔁 Putar ulang lagu yang sedang diputar terus-menerus")
async def cmd_loop(interaction: discord.Interaction):
    vc = await check_same_voice_channel(interaction, require_playing=True)
    if not vc:
        return

    queue = bot.get_queue(interaction.guild.id)
    queue.is_looping = not queue.is_looping
    status_str = "diaktifkan 🔁" if queue.is_looping else "dinonaktifkan ➡️"
    await interaction.response.send_message(f"Loop musik berhasil **{status_str}**")


@bot.tree.command(name="shuffle", description="🔀 Acak urutan lagu dalam antrean")
async def cmd_shuffle(interaction: discord.Interaction):
    """Mengacak urutan lagu di antrean secara acak (Fisher-Yates shuffle)."""
    vc = await check_same_voice_channel(interaction)
    if not vc:
        return

    queue = bot.get_queue(interaction.guild.id)

    if not queue.queue or len(queue.queue) < 2:
        await interaction.response.send_message(
            "❌ Antrean terlalu sedikit untuk diacak! Minimal 2 lagu.", ephemeral=True
        )
        return

    random.shuffle(queue.queue)

    lines = []
    for i, s in enumerate(queue.queue[:8], 1):
        clean = s.title[:35] + ("…" if len(s.title) > 35 else "")
        lines.append(f"`{i}.` {clean} · `{s.duration_str}`")
    if len(queue.queue) > 8:
        lines.append(f"*...dan {len(queue.queue) - 8} lagu lainnya.*")

    embed = styled_embed(
        title="🔀 Antrean Berhasil Diacak!",
        description=f"**{len(queue.queue)} lagu** dalam antrean telah diacak urutannya.",
        color=Theme.SUCCESS,
    )
    add_safe_fields(embed, "📋 Urutan Baru", lines, max_chars=950)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="acak", description="🔀 Acak urutan antrean lagu (alias untuk /shuffle)")
async def cmd_acak(interaction: discord.Interaction):
    """Mengacak urutan antrean lagu (alias untuk perintah /shuffle)."""
    await cmd_shuffle(interaction)


@bot.tree.command(name="seek", description="⏩ Loncat ke posisi waktu tertentu dalam lagu yang sedang diputar")
@app_commands.describe(waktu="Posisi waktu tujuan (format: detik, MM:SS, atau HH:MM:SS)")
async def cmd_seek(interaction: discord.Interaction, waktu: str):
    """Melompat ke posisi tertentu dalam lagu menggunakan hot-reload FFmpeg."""
    vc = await check_same_voice_channel(interaction, require_playing=True)
    if not vc:
        return

    guild_id = interaction.guild.id
    queue = bot.get_queue(guild_id)

    if not queue.current:
        await interaction.response.send_message(
            "❌ Tidak ada lagu yang sedang diputar!", ephemeral=True
        )
        return

    # Parse time string: "90", "1:30", "01:30", "1:01:30"
    parts = waktu.strip().split(":")
    try:
        if len(parts) == 1:
            target_sec = int(parts[0])
        elif len(parts) == 2:
            target_sec = int(parts[0]) * 60 + int(parts[1])
        elif len(parts) == 3:
            target_sec = int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
        else:
            raise ValueError("Format tidak valid")
    except ValueError:
        await interaction.response.send_message(
            "❌ Format waktu tidak valid! Gunakan: `detik` (misal `90`), `MM:SS` (misal `1:30`), atau `HH:MM:SS`",
            ephemeral=True,
        )
        return

    target_sec = max(0, target_sec)
    if queue.current.duration and target_sec > queue.current.duration:
        await interaction.response.send_message(
            f"❌ Posisi `{format_duration(target_sec)}` melebihi durasi lagu (`{queue.current.duration_str}`)!",
            ephemeral=True,
        )
        return

    # Hot-reload audio pada posisi baru (mirip apply_audio_filter)
    was_paused = vc.is_paused()
    queue.is_reloading = True
    try:
        vc.stop()
    except Exception:
        pass

    try:
        new_source = create_audio_source(
            queue.current, filter_key=queue.audio_filter, start_time=target_sec
        )
        volume_transformer = InterruptableVolumeTransformer(
            new_source, volume=queue.volume
        )

        def after_cb(error):
            if queue.is_reloading:
                return
            if error:
                logger.error(f"Error playback after seek: {error}")
            bot.loop.call_soon_threadsafe(play_next_song, guild_id, True)

        vc.play(volume_transformer, after=after_cb)

        # Perbarui timing tracker
        now = time.time()
        queue.song_start_time = now - target_sec
        queue.paused_duration = 0.0
        if was_paused:
            vc.pause()
            queue.pause_start_time = now
        else:
            queue.pause_start_time = 0.0

        await interaction.response.send_message(
            f"⏩ Meloncat ke posisi **`{format_duration(target_sec)}`** pada **{queue.current.title}**"
        )
    except Exception as e:
        logger.error(f"Seek error: {e}", exc_info=True)
        await interaction.response.send_message(
            f"❌ Gagal melakukan seek: `{e}`", ephemeral=True
        )
    finally:
        queue.is_reloading = False


@bot.tree.command(name="history", description="📝 Lihat riwayat lagu yang baru saja diputar")
async def cmd_history(interaction: discord.Interaction):
    """Menampilkan daftar lagu terakhir yang sudah selesai diputar."""
    queue = bot.get_queue(interaction.guild.id)

    if not queue.recent_history:
        await interaction.response.send_message(
            "📝 Belum ada riwayat lagu. Putar beberapa lagu terlebih dahulu!", ephemeral=True
        )
        return

    lines = []
    for i, s in enumerate(reversed(queue.recent_history), 1):
        clean = s.title[:38] + ("…" if len(s.title) > 38 else "")
        uploader = (s.uploader[:18] + "…") if s.uploader and len(s.uploader) > 18 else (s.uploader or "?")
        lines.append(f"`{i}.` [{clean}]({s.webpage_url}) · `{s.duration_str}` — {uploader}")

    embed = styled_embed(
        title="📝 Riwayat Lagu Terakhir",
        description=f"Menampilkan **{len(queue.recent_history)}** lagu terakhir yang sudah diputar:",
        color=Theme.INFO,
    )
    add_safe_fields(embed, "🎵 Riwayat", lines, max_chars=950)
    embed.set_footer(text=f"Lagu terbaru di atas  •  {Theme.BRAND_NAME}")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="filter", description="🎛️ Pasang efek audio DSP (Bassboost, Nightcore, Slowed, 8D, Lofi, dll.)")
@app_commands.describe(jenis="Pilih efek audio filter yang ingin dipasang atau reset")
@app_commands.choices(
    jenis=[
        app_commands.Choice(name="⏹️ Reset / Normal (Tanpa Filter)", value="reset"),
        app_commands.Choice(name="🔊 Bass Boost (Dentuman Rendah Kuat)", value="bassboost"),
        app_commands.Choice(name="⚡ Nightcore (Speed Up + High Pitch)", value="nightcore"),
        app_commands.Choice(name="🌧️ Slowed + Reverb (Vibe Sendu & Santai)", value="slowed"),
        app_commands.Choice(name="🎧 8D Audio (Surround Berputar Kiri-Kanan)", value="8d"),
        app_commands.Choice(name="☕ Lo-Fi Warm (Warm Vintage Low-Pass)", value="lofi"),
        app_commands.Choice(name="🎤 Karaoke / Vocal Cut (Peredam Vokal)", value="karaoke"),
        app_commands.Choice(name="✨ Treble Boost (Instrumen Tinggi Lebih Jernih)", value="treble"),
    ]
)
async def cmd_filter(interaction: discord.Interaction, jenis: Optional[app_commands.Choice[str]] = None):
    vc = await check_same_voice_channel(interaction)
    if not vc:
        return

    guild_id = interaction.guild.id
    queue = bot.get_queue(guild_id)

    if jenis is None:
        current_flt = queue.audio_filter or "reset"
        current_name = AUDIO_FILTERS[current_flt]["name"]
        current_emoji = AUDIO_FILTERS[current_flt]["emoji"]

        embed = discord.Embed(
            title="",
            description=(
                f"### 🎛️ Audio DSP Filters\n"
                f"{Theme.SEPARATOR}\n"
                f"Pilih efek audio untuk mengubah karakter dan vibe suara musik secara langsung.\n"
                f"Efek langsung diterapkan pada lagu yang sedang berputar tanpa memuat ulang dari awal!\n\n"
                f"**Filter Aktif Saat Ini:** {current_emoji} **{current_name}**\n\n"
                "Pilih efek dari menu dropdown di bawah:"
            ),
            color=Theme.PLAYING,
        )

        async def on_filter_selected(select_inter: discord.Interaction, chosen_key: str, view_instance):
            res = apply_audio_filter(guild_id, chosen_key)
            status_desc = (
                f"Efek berhasil diubah menjadi: {res['emoji']} **{res['name']}**\n\n"
                f"📝 *{res['desc']}*"
            )
            if res["reloaded"]:
                status_desc += f"\n\n⚡ *Lagu saat ini langsung di-reload pada detik `{format_duration(int(res['elapsed']))}`!*"

            res_embed = styled_embed(
                title=f"{res['emoji']} Audio Filter Diperbarui",
                description=status_desc,
                color=Theme.SUCCESS if chosen_key != "reset" else Theme.INFO,
            )
            await select_inter.response.edit_message(embed=res_embed, view=view_instance)

        view = FilterSelectView(interaction.user, queue.audio_filter, on_filter_selected)
        await interaction.response.send_message(embed=embed, view=view)
        return

    res = apply_audio_filter(guild_id, jenis.value)
    status_desc = (
        f"Efek berhasil diubah menjadi: {res['emoji']} **{res['name']}**\n\n"
        f"📝 *{res['desc']}*"
    )
    if res["reloaded"]:
        status_desc += f"\n\n⚡ *Lagu saat ini langsung di-reload pada detik `{format_duration(int(res['elapsed']))}`!*"

    embed = styled_embed(
        title=f"{res['emoji']} Audio Filter Diperbarui",
        description=status_desc,
        color=Theme.SUCCESS if jenis.value != "reset" else Theme.INFO,
    )
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="autoplay", description="📻 Pengaturan AutoPlay musik 24/7 (YouTube / AI / Genre)")
@app_commands.describe(
    mode="Pilih mode AutoPlay (YouTube Mix / AI Gemini / ON / OFF)",
    genre="Opsional: Tentukan genre lagu tertentu untuk AutoPlay 24/7",
)
@app_commands.choices(
    mode=[
        app_commands.Choice(name="▶️ YouTube Autoplay (Sama seperti di YouTube)", value="youtube"),
        app_commands.Choice(name="🤖 AI Autoplay (Rekomendasi Cerdas Gemini)", value="ai"),
        app_commands.Choice(name="ON (AutoPlay aktif)", value="on"),
        app_commands.Choice(name="OFF (AutoPlay mati)", value="off"),
    ],
    genre=[
        app_commands.Choice(name="☕ Lofi & Chill Study", value="lofi"),
        app_commands.Choice(name="🇮🇩 Pop Hits Indonesia", value="indonesia"),
        app_commands.Choice(name="🌎 Global Pop & Billboard", value="pop"),
        app_commands.Choice(name="⚡ EDM & Gaming", value="edm"),
        app_commands.Choice(name="🎷 Jazz & Cafe Vibes", value="jazz"),
        app_commands.Choice(name="🌧️ Galau & Akustik Sendu", value="galau"),
        app_commands.Choice(name="🎸 Rock & Alternative", value="rock"),
        app_commands.Choice(name="🌸 Anime & J-Pop", value="anime"),
        app_commands.Choice(name="🎹 Piano & Focus Instrumental", value="piano"),
        app_commands.Choice(name="💤 Sleep & Deep Ambient", value="ambient"),
        app_commands.Choice(name="⏹️ Hapus Filter Genre (AutoPlay Bebas)", value="off"),
    ],
)
async def cmd_autoplay(
    interaction: discord.Interaction,
    mode: Optional[app_commands.Choice[str]] = None,
    genre: Optional[app_commands.Choice[str]] = None,
):
    guild_id = interaction.guild.id
    vc = bot.get_guild_voice_client(guild_id)
    if vc and vc.is_connected() and vc.channel:
        if not interaction.user.voice or not interaction.user.voice.channel or interaction.user.voice.channel.id != vc.channel.id:
            await interaction.response.send_message(
                f"❌ Kamu harus berada di voice channel yang sama dengan bot (**🔊 {vc.channel.name}**) untuk mengatur AutoPlay!",
                ephemeral=True,
            )
            return

    queue = bot.get_queue(guild_id)

    if mode:
        if mode.value == "off":
            queue.autoplay = False
        elif mode.value == "youtube":
            queue.autoplay = True
            queue.autoplay_mode = "youtube"
        elif mode.value == "ai":
            queue.autoplay = True
            queue.autoplay_mode = "ai"
        elif mode.value == "on":
            queue.autoplay = True
    elif genre is None:
        queue.autoplay = not queue.autoplay

    if genre:
        queue.autoplay_genre = None if genre.value == "off" else genre.value

    queue.manual_stopped = False
    genre_data = GENRE_PLAYLISTS.get(queue.autoplay_genre) if queue.autoplay_genre else None
    genre_info = f" (Genre: {genre_data['emoji']} **{genre_data['name']}**)" if genre_data else ""
    mode_label = " [YouTube Up Next ▶️]" if getattr(queue, "autoplay_mode", "youtube") == "youtube" else " [AI Gemini 🤖]"

    status_str = f"diaktifkan 📻{mode_label}{genre_info}" if queue.autoplay else "dinonaktifkan ⏹️"

    vc = bot.get_guild_voice_client(guild_id)
    if queue.autoplay and vc and vc.is_connected() and not vc.is_playing() and not vc.is_paused():
        queue.text_channel = interaction.channel
        asyncio.create_task(handle_autoplay(guild_id))

    await interaction.response.send_message(f"AutoPlay berhasil **{status_str}**")


async def execute_radio(interaction: discord.Interaction, genre_val: Optional[str] = None):
    await interaction.response.defer()
    vc = await ensure_voice_connection(interaction)
    if not vc:
        return

    guild_id = interaction.guild.id

    if genre_val:
        await apply_genre_playlist(
            guild_id=guild_id,
            channel=interaction.channel,
            user=interaction.user,
            genre_key=genre_val,
            interaction=interaction,
        )
    else:
        async def on_genre_selected(inter: discord.Interaction, chosen_key: str, view: GenreSelectView):
            await inter.response.defer()
            await apply_genre_playlist(
                guild_id=guild_id,
                channel=inter.channel,
                user=inter.user,
                genre_key=chosen_key,
                interaction=inter,
            )

        view = GenreSelectView(interaction.user, on_genre_selected)
        embed = discord.Embed(
            title="",
            description=(
                f"### 📻 Pilih Stasiun Radio\n"
                f"{Theme.SEPARATOR_THIN}\n"
                "Pilih genre atau mood musik dari menu di bawah.\n"
                "Bot akan menyusun playlist dan memutarnya **non-stop 24/7**!"
            ),
            color=Theme.RADIO,
        )
        embed.set_footer(text=Theme.BRAND_NAME)
        await interaction.followup.send(embed=embed, view=view)


@bot.tree.command(name="radio", description="📻 Auto-Playlist 24/7 berdasarkan genre musik atau mood")
@app_commands.describe(genre="Pilih genre lagu langsung, atau kosongkan untuk membuka menu dropdown")
@app_commands.choices(
    genre=[
        app_commands.Choice(name="☕ Lofi & Chill Study", value="lofi"),
        app_commands.Choice(name="🇮🇩 Pop Hits Indonesia", value="indonesia"),
        app_commands.Choice(name="🌎 Global Pop & Billboard", value="pop"),
        app_commands.Choice(name="⚡ EDM & Gaming", value="edm"),
        app_commands.Choice(name="🎷 Jazz & Cafe Vibes", value="jazz"),
        app_commands.Choice(name="🌧️ Galau & Akustik Sendu", value="galau"),
        app_commands.Choice(name="🎸 Rock & Alternative", value="rock"),
        app_commands.Choice(name="🌸 Anime & J-Pop", value="anime"),
        app_commands.Choice(name="🎹 Piano & Focus Instrumental", value="piano"),
        app_commands.Choice(name="💤 Sleep & Deep Ambient", value="ambient"),
        app_commands.Choice(name="⏹️ Nonaktifkan Radio Genre (Off)", value="off"),
    ]
)
async def cmd_radio(
    interaction: discord.Interaction,
    genre: Optional[app_commands.Choice[str]] = None,
):
    await execute_radio(interaction, genre.value if genre else None)


@bot.tree.command(name="genre", description="📻 Buka menu pilihan genre lagu (Auto-Playlist)")
async def cmd_genre(interaction: discord.Interaction):
    await execute_radio(interaction, None)


@bot.tree.command(name="podcast", description="🎙️ Dengarkan podcast populer, cari topik, atau trending minggu ini")
@app_commands.choices(
    kategori=[
        app_commands.Choice(name="🔥 Trending Minggu Ini (Talkshow & Populer)", value="trending"),
        app_commands.Choice(name="😂 Komedi & Obrolan Santai (PWK, Agak Laen, Vindes)", value="komedi"),
        app_commands.Choice(name="👻 Cerita Horor & Misteri (Lentera Malam, RJL 5)", value="horor"),
        app_commands.Choice(name="🧠 Bisnis, Karir & Edukasi (Endgame, Raymond)", value="bisnis"),
        app_commands.Choice(name="🌍 Global & Science (Joe Rogan, Huberman Lab)", value="global"),
    ]
)
@app_commands.describe(
    kategori="Pilih kategori podcast trending minggu ini",
    cari="Cari topik atau channel podcast spesifik (misal: 'Agak Laen Boris', 'AI Masa Depan')"
)
async def cmd_podcast(
    interaction: discord.Interaction,
    kategori: Optional[app_commands.Choice[str]] = None,
    cari: Optional[str] = None,
):
    await interaction.response.defer()
    vc = await ensure_voice_connection(interaction)
    if not vc:
        return

    guild_id = interaction.guild.id
    queue = bot.get_queue(guild_id)
    queue.text_channel = interaction.channel

    async def on_episode_chosen(inter: discord.Interaction, ep: dict, view_instance):
        for item in view_instance.children:
            item.disabled = True
        try:
            await inter.response.edit_message(view=view_instance)
        except Exception:
            pass

        target_url = ep.get("url")
        song = await YTDLSource.get_song(target_url, requester=interaction.user, is_podcast=True)
        if not song:
            await inter.followup.send(f"❌ Gagal memuat audio podcast: **{ep['title']}**", ephemeral=True)
            return

        queue.add(song)
        if not vc.is_playing() and not vc.is_paused():
            play_next_song(guild_id, notify_channel=False)
            embed = build_now_playing_embed(
                song=song,
                queue=queue,
                voice_client=vc,
                connected_since=bot.connected_since.get(guild_id),
            )
            ctrl_view = MusicControlView(guild_id, bot)
            await inter.followup.send(
                embed=embed,
                view=ctrl_view,
                silent=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        else:
            embed = styled_embed(
                title="📥 Podcast Ditambahkan ke Antrean",
                description=(
                    f"**[{song.title}]({song.webpage_url})**\n"
                    f"👤 {song.uploader} · ⏱️ `{song.duration_str}`\n\n"
                    f"📍 Posisi: **#{len(queue.queue)}** dalam antrean"
                ),
                color=Theme.RADIO,
                thumbnail=song.thumbnail,
            )
            await inter.followup.send(
                embed=embed,
                silent=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )

    # 1. Jika parameter 'cari' diisi
    if cari:
        query = f"{cari} podcast full"
        episodes = await search_podcast_episodes(query, max_results=5)
        if not episodes:
            await interaction.followup.send(f"❌ Tidak ditemukan episode podcast untuk pencarian: `{cari}`")
            return

        embed = styled_embed(
            title=f"🔍 Hasil Pencarian Podcast: {cari[:40]}",
            description="Pilih episode yang ingin didengarkan dari menu dropdown di bawah:",
            color=Theme.RADIO,
        )
        view = PodcastSelectView(episodes, interaction.user, on_episode_chosen)
        await interaction.followup.send(embed=embed, view=view)
        return

    # 2. Jika parameter 'kategori' dipilih langsung
    if kategori:
        cat_key = kategori.value
        cat_data = PODCAST_CATEGORIES.get(cat_key, PODCAST_CATEGORIES["trending"])
        episodes = await search_podcast_episodes(cat_data["query"], max_results=5)
        if not episodes:
            await interaction.followup.send(f"❌ Gagal memuat episode trending untuk kategori `{cat_data['name']}`.")
            return

        embed = styled_embed(
            title=f"🎙️ Podcast {cat_data['emoji']} {cat_data['name']}",
            description=(
                f"{cat_data['desc']}\n\n"
                "Pilih episode podcast terbaru minggu ini dari menu dropdown di bawah:"
            ),
            color=Theme.RADIO,
        )
        view = PodcastSelectView(episodes, interaction.user, on_episode_chosen)
        await interaction.followup.send(embed=embed, view=view)
        return

    # 3. Jika tanpa parameter, tampilkan menu kategori interaktif
    async def on_cat_picked(inter: discord.Interaction, picked_key: str, cat_view_inst):
        for item in cat_view_inst.children:
            item.disabled = True
        try:
            await inter.response.edit_message(content="🔍 Mengambil episode podcast trending minggu ini...", view=cat_view_inst)
        except Exception:
            pass

        cat_info = PODCAST_CATEGORIES.get(picked_key, PODCAST_CATEGORIES["trending"])
        eps = await search_podcast_episodes(cat_info["query"], max_results=5)
        if not eps:
            await inter.followup.send(f"❌ Tidak ada episode ditemukan untuk kategori `{cat_info['name']}`.", ephemeral=True)
            return

        sub_embed = styled_embed(
            title=f"🎙️ Podcast {cat_info['emoji']} {cat_info['name']}",
            description=(
                f"{cat_info['desc']}\n\n"
                "Pilih episode podcast terbaru minggu ini dari menu dropdown di bawah:"
            ),
            color=Theme.RADIO,
        )
        sub_view = PodcastSelectView(eps, interaction.user, on_episode_chosen)
        await inter.followup.send(embed=sub_embed, view=sub_view)

    cat_menu_embed = styled_embed(
        title="🎙️ Podcast Discovery & Trending Minggu Ini",
        description=(
            "Jelajahi talkshow santai, komedi, kisah horor, dan edukasi terpopuler.\n\n"
            "Pilih kategori podcast yang ingin kamu dengarkan di bawah:"
        ),
        color=Theme.RADIO,
    )
    for k, v in PODCAST_CATEGORIES.items():
        cat_menu_embed.add_field(
            name=f"{v['emoji']} {v['name']}",
            value=f"{v['desc']}",
            inline=False,
        )
    cat_view = PodcastCategoryView(interaction.user, on_cat_picked)
    await interaction.followup.send(embed=cat_menu_embed, view=cat_view)


async def execute_ai_playlist(
    interaction: discord.Interaction,
    prompt: str,
    jumlah: int = 5,
):
    await interaction.response.defer()
    vc = await ensure_voice_connection(interaction)
    if not vc:
        return

    guild_id = interaction.guild.id
    queue = bot.get_queue(guild_id)
    queue.text_channel = interaction.channel

    jumlah = max(3, min(10, jumlah or 5))

    status_embed = discord.Embed(
        title="",
        description=(
            f"### 🤖 AI DJ sedang meracik...\n"
            f"{Theme.SEPARATOR_THIN}\n"
            f"Menganalisis vibe: *\"{prompt}\"*\n"
            f"Meracik **{jumlah} lagu** terbaik untukmu..."
        ),
        color=Theme.AI,
    )
    status_embed.set_footer(text=f"Powered by Google Gemini  •  {Theme.BRAND_NAME}")
    msg = await interaction.followup.send(embed=status_embed)

    ai_data = await generate_ai_playlist(prompt, track_count=jumlah)
    if not ai_data or not ai_data.get("tracks"):
        err_embed = styled_embed(
            title="❌ Gagal Meracik Playlist",
            description="AI sedang mengalami kendala. Silakan coba sesaat lagi dengan deskripsi lain.",
            color=Theme.ERROR,
        )
        await msg.edit(embed=err_embed)
        return

    playlist_title = ai_data.get("title", "AI Curated Playlist")
    vibe_desc = ai_data.get("vibe", "")
    tracks = ai_data.get("tracks", [])

    loaded_songs = []
    for item in tracks:
        song_title = item.get("title", "")
        artist = item.get("artist", "")
        search_query = f"{artist} {song_title}".strip()
        if not search_query:
            continue

        try:
            song = await YTDLSource.get_song(search_query, requester=interaction.user)
            if song:
                queue.add(song)
                loaded_songs.append(song)
        except Exception as e:
            logger.warning(f"Gagal memuat lagu AI '{search_query}': {e}")

    if not loaded_songs:
        err_embed = styled_embed(
            title="❌ Lagu Tidak Ditemukan",
            description="AI telah merekomendasikan lagu, namun bot gagal menemukan stream audio di YouTube.",
            color=Theme.ERROR,
        )
        await msg.edit(embed=err_embed)
        return

    if vc and not vc.is_playing() and not vc.is_paused():
        play_next_song(guild_id)

    res_embed = discord.Embed(
        title="",
        description=(
            f"### ✨ {playlist_title}\n"
            f"{Theme.SEPARATOR_THIN}\n"
            f"*{vibe_desc}*\n\n"
            f"✅ Berhasil menambahkan **{len(loaded_songs)} lagu** ke antrean!"
        ),
        color=Theme.AI,
    )
    safe_prompt = prompt[:250] + "..." if len(prompt) > 250 else prompt
    res_embed.add_field(
        name="🎯 Prompt",
        value=f"> *\"{safe_prompt}\"*",
        inline=False,
    )

    track_lines = []
    for i, s in enumerate(loaded_songs, start=1):
        clean_title = s.title[:38] + ("…" if len(s.title) > 38 else "")
        clean_uploader = s.uploader[:20] + ("…" if len(s.uploader) > 20 else "")
        track_lines.append(f"`{i}.` [{clean_title}]({s.webpage_url}) · `{s.duration_str}` — {clean_uploader}")
    add_safe_fields(res_embed, name="🎶 Daftar Lagu", lines=track_lines, max_chars=950, inline=False)
    res_embed.set_footer(
        text=f"Powered by Google Gemini  •  Diminta oleh {interaction.user.display_name}  •  {Theme.BRAND_NAME}",
        icon_url=interaction.user.display_avatar.url,
    )

    view = MusicControlView(guild_id, bot)
    await msg.edit(embed=res_embed, view=view)


@bot.tree.command(name="aiplaylist", description="🤖 Minta AI meracik playlist custom berdasarkan mood, vibe, atau situasi kamu")
@app_commands.describe(
    prompt="Ceritakan mood, situasi, atau suasana yang kamu inginkan (misal: lagu galau akustik indo)",
    jumlah="Jumlah lagu yang ingin diracik oleh AI (3 - 10 lagu, default: 5)",
)
async def cmd_aiplaylist(
    interaction: discord.Interaction,
    prompt: str,
    jumlah: Optional[int] = 5,
):
    await execute_ai_playlist(interaction, prompt=prompt, jumlah=jumlah or 5)


@bot.tree.command(name="aidj", description="🤖 Minta AI DJ meracik playlist custom instan dari vibe kamu")
@app_commands.describe(vibe="Deskripsikan suasana/vibe lagu yang kamu inginkan")
async def cmd_aidj(interaction: discord.Interaction, vibe: str):
    await execute_ai_playlist(interaction, prompt=vibe, jumlah=5)


class RecommendSelectView(discord.ui.View):
    """View berisi tombol untuk langsung memutar salah satu lagu rekomendasi AI."""

    def __init__(self, guild_id: int, user: discord.User, recommendations: list):
        super().__init__(timeout=120)
        self.guild_id = guild_id
        self.user = user
        self.recommendations = recommendations

        # Tombol lagu utama
        if len(recommendations) > 0:
            rec = recommendations[0]
            btn_title = rec.get("title", "")[:20]
            btn_artist = rec.get("artist", "")[:12]
            label = f"▶️ {btn_artist} - {btn_title}".strip()
            btn_main = discord.ui.Button(
                label=label, style=discord.ButtonStyle.success, custom_id="rec_main"
            )
            btn_main.callback = self._create_callback(0)
            self.add_item(btn_main)

        # Tombol alternatif
        for i in range(1, len(recommendations)):
            rec = recommendations[i]
            btn_title = rec.get("title", "")[:22]
            label = f"🔀 Alt {i}: {btn_title}".strip()
            btn_alt = discord.ui.Button(
                label=label, style=discord.ButtonStyle.secondary, custom_id=f"rec_alt_{i}"
            )
            btn_alt.callback = self._create_callback(i)
            self.add_item(btn_alt)

    def _create_callback(self, index: int):
        async def callback(interaction: discord.Interaction):
            if interaction.user.id != self.user.id:
                await interaction.response.send_message(
                    "❌ Hanya pemanggil /recommend yang dapat memilih!", ephemeral=True
                )
                return

            rec = self.recommendations[index]
            query = f"{rec.get('artist', '')} {rec.get('title', '')}".strip()
            await interaction.response.defer()

            vc = await ensure_voice_connection(interaction)
            if not vc:
                return

            queue = bot.get_queue(self.guild_id)
            queue.text_channel = interaction.channel

            try:
                song = await YTDLSource.get_song(query, requester=interaction.user)
                if song:
                    queue.add(song)
                    for child in self.children:
                        child.disabled = True
                    try:
                        await interaction.message.edit(view=self)
                    except Exception:
                        pass

                    if not vc.is_playing() and not vc.is_paused():
                        play_next_song(self.guild_id)

                    await interaction.followup.send(
                        f"✅ **{song.title}** (`{song.duration_str}`) berhasil ditambahkan ke antrean dari rekomendasi AI!"
                    )
                else:
                    await interaction.followup.send(
                        f"❌ Tidak dapat memuat streaming audio untuk `{query}`.",
                        ephemeral=True,
                    )
            except Exception as e:
                await interaction.followup.send(
                    f"❌ Gagal memuat lagu: `{e}`", ephemeral=True
                )

        return callback


@bot.tree.command(name="recommend", description="🤖 Rekomendasi lagu berikutnya oleh AI Gemini berdasarkan lagu sekarang / riwayat")
async def cmd_recommend(interaction: discord.Interaction):
    """Minta rekomendasi lagu dari AI kurator berdasarkan riwayat lagu yang sedang didengarkan."""
    guild_id = interaction.guild.id
    queue = bot.get_queue(guild_id)

    # Kumpulkan riwayat untuk dianalisis
    history_to_analyze = []
    if queue.current:
        history_to_analyze.append(queue.current)
    if queue.recent_history:
        for s in reversed(queue.recent_history[-5:]):
            if not queue.current or s.title != queue.current.title:
                history_to_analyze.append(s)

    if not history_to_analyze:
        await interaction.response.send_message(
            "❌ Belum ada lagu yang diputar untuk dianalisis! Putar lagu terlebih dahulu atau gunakan `/aidj`.",
            ephemeral=True,
        )
        return

    await interaction.response.defer()

    played_titles = [s.title for s in queue.recent_history]
    if queue.current:
        played_titles.append(queue.current.title)

    ai_rec = await recommend_next_song(history_to_analyze, played_titles=played_titles)
    if not ai_rec:
        await interaction.followup.send(
            "❌ AI kurator sedang berhalangan memberikan rekomendasi. Silakan coba lagi nanti!",
            ephemeral=True,
        )
        return

    rec_title = ai_rec.get("title", "Unknown")
    rec_artist = ai_rec.get("artist", "Unknown")
    rec_theme = ai_rec.get("theme", "Music Vibe")
    rec_reason = ai_rec.get(
        "reason", "Lagu ini cocok dengan alur musik yang sedang diputar."
    )
    alternatives = ai_rec.get("alternatives", [])

    embed = styled_embed(
        title="🤖 Rekomendasi Musik AI Kurator",
        description=(
            f"Berdasarkan analisis riwayat lagu:\n\n"
            f"### 🎵 Rekomendasi Utama:\n**{rec_artist} — {rec_title}**\n\n"
            f"🏷️ **Vibe / Subgenre:** `{rec_theme}`\n"
            f"💡 **Alasan:** *\"{rec_reason}\"*\n"
        ),
        color=Theme.AI,
    )

    alt_lines = []
    for i, alt in enumerate(alternatives, 1):
        alt_lines.append(f"`{i}.` **{alt.get('artist')}** — {alt.get('title')}")
    if alt_lines:
        embed.add_field(
            name="✨ Alternatif Cadangan", value="\n".join(alt_lines), inline=False
        )

    embed.set_footer(
        text=f"Klik tombol di bawah untuk langsung memutar  •  Powered by Gemini  •  {Theme.BRAND_NAME}"
    )

    all_options = [{"title": rec_title, "artist": rec_artist}] + alternatives
    view = RecommendSelectView(guild_id, interaction.user, all_options)
    await interaction.followup.send(embed=embed, view=view)


# ─── Slash Commands: Playlist Manager ────────────────────────────────
playlist_group = app_commands.Group(
    name="playlist", description="📁 Simpan, muat, dan kelola antrean playlist pribadi kamu"
)


async def playlist_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> List[app_commands.Choice[str]]:
    playlists = await database.get_playlists(interaction.user.id, interaction.guild.id)
    choices = []
    for p in playlists:
        name = p["name"]
        if not current or current.lower() in name.lower():
            count = p["track_count"]
            choices.append(app_commands.Choice(name=f"{name} ({count} lagu)", value=name))
    return choices[:25]


@playlist_group.command(name="save", description="💾 Simpan antrean lagu saat ini menjadi playlist baru")
@app_commands.describe(nama="Nama untuk playlist ini (misal: Santai Sore, Workout Beat)")
async def playlist_save(interaction: discord.Interaction, nama: str):
    queue = bot.get_queue(interaction.guild.id)
    tracks_to_save = []
    if queue.current:
        tracks_to_save.append(
            {
                "title": queue.current.title,
                "url": queue.current.webpage_url,
                "duration": queue.current.duration,
                "duration_str": queue.current.duration_str,
                "uploader": queue.current.uploader,
            }
        )
    for s in queue.queue:
        tracks_to_save.append(
            {
                "title": s.title,
                "url": s.webpage_url,
                "duration": s.duration,
                "duration_str": s.duration_str,
                "uploader": s.uploader,
            }
        )

    if not tracks_to_save:
        await interaction.response.send_message(
            "❌ Tidak ada lagu di antrean untuk disimpan!", ephemeral=True
        )
        return

    clean_name = nama.strip()[:40]
    success = await database.save_playlist(
        interaction.user.id, interaction.guild.id, clean_name, tracks_to_save
    )

    if success:
        embed = styled_embed(
            title="💾 Playlist Berhasil Disimpan!",
            description=(
                f"Playlist **`{clean_name}`** berisi **{len(tracks_to_save)} lagu** telah disimpan ke database.\n\n"
                f"Gunakan `/playlist load nama:{clean_name}` untuk memutar kapan saja."
            ),
            color=Theme.SUCCESS,
        )
        await interaction.response.send_message(embed=embed)
    else:
        await interaction.response.send_message(
            f"❌ Gagal menyimpan playlist `{clean_name}`.", ephemeral=True
        )


@playlist_group.command(name="load", description="📂 Muat playlist yang sudah disimpan ke dalam antrean")
@app_commands.describe(
    nama="Pilih playlist yang ingin dimuat",
    acak="Acak urutan lagu dalam playlist saat dimuat (opsional)",
)
@app_commands.autocomplete(nama=playlist_autocomplete)
async def playlist_load(interaction: discord.Interaction, nama: str, acak: bool = False):
    await interaction.response.defer()
    tracks = await database.load_playlist(
        interaction.user.id, interaction.guild.id, nama.strip()
    )

    if not tracks:
        await interaction.followup.send(
            f"❌ Playlist **`{nama}`** tidak ditemukan atau kosong!", ephemeral=True
        )
        return

    if acak:
        random.shuffle(tracks)

    vc = await ensure_voice_connection(interaction)
    if not vc:
        return

    guild_id = interaction.guild.id
    queue = bot.get_queue(guild_id)
    queue.text_channel = interaction.channel

    total_playlist_tracks = len(tracks)

    # 1. Muat lagu pertama secara instan (< 2 detik) agar langsung berputar tanpa menunggu
    first_track_info = tracks[0]
    first_target = first_track_info.get("url") or first_track_info.get("title")
    first_song = None
    try:
        first_song = await YTDLSource.get_song(first_target, requester=interaction.user)
    except Exception as e:
        logger.warning(f"Gagal memuat lagu pertama playlist '{first_target}': {e}")

    if not first_song:
        # Jika lagu pertama gagal, coba cari dari lagu kedua / alternatif
        for alt_t in tracks[1:]:
            alt_target = alt_t.get("url") or alt_t.get("title")
            if not alt_target:
                continue
            try:
                first_song = await YTDLSource.get_song(alt_target, requester=interaction.user)
                if first_song:
                    break
            except Exception:
                pass

    if not first_song:
        await interaction.followup.send(
            f"❌ Gagal memuat audio stream lagu dari playlist `{nama}`.", ephemeral=True
        )
        return

    queue.add(first_song)
    if not vc.is_playing() and not vc.is_paused():
        play_next_song(guild_id)

    # Kirim respons awal cepat ke user (Musik sudah langsung berputar!)
    mode_str = " *(Urutan Diacak 🔀)*" if acak else ""
    initial_desc = (
        f"Memuat playlist **`{nama}`**{mode_str} ({total_playlist_tracks} lagu).\n\n"
        f"▶️ **Sedang Diputar:** [{first_song.title}]({first_song.webpage_url})\n"
    )
    if total_playlist_tracks > 1:
        initial_desc += f"⏳ *Menambahkan {total_playlist_tracks - 1} lagu lainnya ke antrean di latar belakang...*"
    else:
        initial_desc += "✅ *Playlist berisi 1 lagu berhasil dimuat ke antrean.*"

    embed = styled_embed(
        title="📂 Playlist Mulai Diputar!",
        description=initial_desc,
        color=Theme.SUCCESS,
    )
    view = MusicControlView(guild_id, bot)
    followup_msg = await interaction.followup.send(embed=embed, view=view)

    # Jika hanya 1 lagu, selesai
    if total_playlist_tracks <= 1:
        return

    # 2. Muat sisa lagu secara paralel di background (5 concurrent workers)
    remaining_tracks = tracks[1:]
    queue.is_loading_playlist = True

    async def load_remaining_background():
        try:
            sem = asyncio.Semaphore(5)

            async def fetch_one(idx, t):
                async with sem:
                    if queue.manual_stopped:
                        return (idx, None)
                    u_or_t = t.get("url") or t.get("title")
                    if not u_or_t:
                        return (idx, None)
                    try:
                        s = await YTDLSource.get_song(u_or_t, requester=interaction.user)
                        return (idx, s)
                    except Exception as err:
                        logger.warning(f"Gagal memuat lagu playlist idx {idx}: {err}")
                        return (idx, None)

            tasks = [fetch_one(i, t) for i, t in enumerate(remaining_tracks, start=2)]
            results = await asyncio.gather(*tasks)

            # Sortir agar urutan playlist tetap sesuai urutan aslinya
            results.sort(key=lambda x: x[0])

            bg_loaded = 0
            for idx, s in results:
                if s and not queue.manual_stopped:
                    queue.add(s)
                    bg_loaded += 1

            total_loaded = 1 + bg_loaded

            try:
                done_embed = styled_embed(
                    title="📂 Playlist Berhasil Dimuat!",
                    description=(
                        f"Berhasil menambahkan seluruh **{total_loaded} lagu** dari playlist **`{nama}`** ke antrean!\n\n"
                        f"▶️ **Sedang Diputar:** [{first_song.title}]({first_song.webpage_url})\n"
                        f"📜 **Total Antrean:** `{len(queue.queue)} lagu menunggu`"
                    ),
                    color=Theme.SUCCESS,
                )
                updated_view = MusicControlView(guild_id, bot)
                await followup_msg.edit(embed=done_embed, view=updated_view)
            except Exception as edit_err:
                logger.debug(f"Gagal update followup embed playlist: {edit_err}")
        finally:
            queue.is_loading_playlist = False

    asyncio.create_task(load_remaining_background())


@playlist_group.command(name="list", description="📋 Tampilkan semua playlist yang tersimpan")
async def playlist_list(interaction: discord.Interaction):
    playlists = await database.get_playlists(interaction.user.id, interaction.guild.id)

    if not playlists:
        await interaction.response.send_message(
            "📁 Kamu belum memiliki playlist yang tersimpan di server ini. Simpan dengan `/playlist save`!",
            ephemeral=True,
        )
        return

    lines = []
    for i, p in enumerate(playlists, 1):
        dt_str = p["created_at"][:10] if p["created_at"] else "-"
        lines.append(
            f"`{i}.` **{p['name']}** — `{p['track_count']} lagu` *(dibuat: {dt_str})*"
        )

    embed = styled_embed(
        title=f"📁 Koleksi Playlist {interaction.user.display_name}",
        description=f"Total: **{len(playlists)} playlist** tersimpan di server ini:\n\n"
        + "\n".join(lines),
        color=Theme.INFO,
    )
    embed.set_footer(
        text=f"Gunakan /playlist load <nama> untuk memutar  •  {Theme.BRAND_NAME}"
    )
    await interaction.response.send_message(embed=embed)


@playlist_group.command(name="delete", description="🗑️ Hapus salah satu playlist yang tersimpan")
@app_commands.describe(nama="Pilih playlist yang ingin dihapus")
@app_commands.autocomplete(nama=playlist_autocomplete)
async def playlist_delete(interaction: discord.Interaction, nama: str):
    success = await database.delete_playlist(
        interaction.user.id, interaction.guild.id, nama.strip()
    )
    if success:
        await interaction.response.send_message(
            f"🗑️ Playlist **`{nama}`** berhasil dihapus.", ephemeral=True
        )
    else:
        await interaction.response.send_message(
            f"❌ Playlist **`{nama}`** tidak ditemukan atau gagal dihapus.",
            ephemeral=True,
        )

bot.tree.add_command(playlist_group)


# ─── Slash Commands: Lyrics & Karaoke ────────────────────────────────
class SingAlongView(discord.ui.View):
    """View interaktif untuk mode Karaoke / Sing-Along dengan synced lyrics."""

    def __init__(
        self,
        guild_id: int,
        title: str,
        artist: str,
        synced_lines: list,
        full_lyrics: str,
    ):
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.title = title
        self.artist = artist
        self.synced_lines = synced_lines
        self.full_lyrics = full_lyrics

    def _render_current_embed(self) -> discord.Embed:
        queue = bot.get_queue(self.guild_id)
        elapsed = queue.get_elapsed_seconds() if queue.current else 0

        # Cari baris yang sedang aktif berdasarkan elapsed seconds
        current_idx = 0
        for i, (ts, text) in enumerate(self.synced_lines):
            if ts <= elapsed:
                current_idx = i
            else:
                break

        lines_output = []
        start_idx = max(0, current_idx - 2)
        end_idx = min(len(self.synced_lines), current_idx + 4)

        for i in range(start_idx, end_idx):
            ts, text = self.synced_lines[i]
            m, s = divmod(int(ts), 60)
            time_tag = f"`{m:02d}:{s:02d}`"
            if i == current_idx:
                lines_output.append(f"▶️ **{time_tag} 🎶 {text} 🎶**")
            else:
                lines_output.append(f"• {time_tag} *{text}*")

        now_str = format_duration(int(elapsed))
        dur_str = (
            queue.current.duration_str
            if (queue.current and queue.current.duration_str)
            else "Live"
        )

        embed = styled_embed(
            title=f"🎤 Karaoke Mode: {self.title}",
            description=(
                f"👤 **{self.artist}** · Posisi: `[{now_str} / {dur_str}]`\n"
                f"{Theme.SEPARATOR_THIN}\n\n"
                + "\n\n".join(lines_output)
            ),
            color=Theme.PRIMARY,
        )
        embed.set_footer(
            text=f"Tekan '🔄 Refresh Lirik' untuk menyinkronkan dengan playback  •  {Theme.BRAND_NAME}"
        )
        return embed

    @discord.ui.button(label="🔄 Refresh Lirik", style=discord.ButtonStyle.primary, emoji="🔄")
    async def refresh_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        embed = self._render_current_embed()
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="📜 Lirik Lengkap", style=discord.ButtonStyle.secondary, emoji="📜")
    async def full_lyrics_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        pages = chunk_lyrics(self.full_lyrics)
        p_view = LyricsPaginationView(
            pages, self.title, self.artist, "LRCLIB Synced", interaction.user
        )
        embed = styled_embed(
            title=f"📜 Lirik Lengkap: {self.title}",
            description=f"👤 **{self.artist}**\n\n{pages[0]}",
            color=Theme.INFO,
        )
        embed.set_footer(text=f"Halaman 1/{len(pages)}  •  {Theme.BRAND_NAME}")
        await interaction.response.send_message(embed=embed, view=p_view, ephemeral=True)


@bot.tree.command(name="singalong", description="🎤 Mode Karaoke dengan lirik tersinkronisasi (Synced Lyrics)")
async def cmd_singalong(interaction: discord.Interaction):
    """Menampilkan lirik karaoke yang sinkron dengan posisi pemutaran lagu saat ini."""
    queue = bot.get_queue(interaction.guild.id)
    if not queue.current:
        await interaction.response.send_message(
            "❌ Tidak ada lagu yang sedang diputar!", ephemeral=True
        )
        return

    await interaction.response.defer()
    song = queue.current
    data = await get_lyrics(song.title, artist=song.uploader or "")

    if not data or not data.get("lyrics"):
        await interaction.followup.send(
            f"❌ Tidak dapat menemukan lirik untuk **{song.title}**.", ephemeral=True
        )
        return

    synced_text = data.get("synced_lyrics")
    parsed_synced = parse_lrc(synced_text) if synced_text else []

    if not parsed_synced:
        # Fallback ke lirik paginasi normal jika belum ada data LRC
        pages = chunk_lyrics(data["lyrics"])
        view = LyricsPaginationView(
            pages,
            data["title"],
            data["artist"],
            data.get("source", "Gemini AI"),
            interaction.user,
            thumbnail=song.thumbnail,
        )
        embed = view.build_embed()
        embed.set_author(
            name="ℹ️ Lirik sinkron detik belum tersedia untuk lagu ini — menampilkan lirik lengkap:"
        )
        await interaction.followup.send(embed=embed, view=view)
        return

    view = SingAlongView(
        guild_id=interaction.guild.id,
        title=data["title"],
        artist=data["artist"],
        synced_lines=parsed_synced,
        full_lyrics=data["lyrics"],
    )
    embed = view._render_current_embed()
    if song.thumbnail:
        embed.set_thumbnail(url=song.thumbnail)
    await interaction.followup.send(embed=embed, view=view)


@bot.tree.command(name="mood", description="🎭 Analisis suasana, emosi, dan estetika dari lagu yang sedang diputar")
async def cmd_mood(interaction: discord.Interaction):
    """Menganalisis vibe dan mood lagu saat ini menggunakan Google Gemini AI."""
    queue = bot.get_queue(interaction.guild.id)
    if not queue.current:
        await interaction.response.send_message(
            "❌ Tidak ada lagu yang sedang diputar!", ephemeral=True
        )
        return

    await interaction.response.defer()
    song = queue.current

    prompt = (
        f"Analisis mood dan estetika lagu berikut:\n"
        f"Judul: {song.title}\n"
        f"Artis: {song.uploader or 'Unknown'}\n\n"
        f"Berikan analisis dalam format JSON murni persis berikut:\n"
        f"{{\n"
        f'  "mood": "2-3 kata kunci emosi/mood (misal: Melankolis, Syahdu, Hangat)",\n'
        f'  "vibe": "1 kalimat puitis/estetik menggambarkan visual atau nuansa musik ini",\n'
        f'  "scene": "Skenario paling cocok mendengarkan lagu ini (misal: Perjalanan malam hujan, kafe sore, belajar)",\n'
        f'  "energy": 5\n'
        f"}}"
    )

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        await interaction.followup.send(
            "❌ GEMINI_API_KEY belum dikonfigurasi.", ephemeral=True
        )
        return

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.4,
            "maxOutputTokens": 300,
            "responseMimeType": "application/json",
        },
    }

    def _fetch_mood():
        import urllib.request
        data = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }
        for model in CANDIDATE_MODELS:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except Exception:
                continue
        return None

    res = await asyncio.to_thread(_fetch_mood)
    if not res:
        await interaction.followup.send(
            "❌ AI sedang tidak bisa diakses, silakan coba lagi.", ephemeral=True
        )
        return

    try:
        raw_text = res["candidates"][0]["content"]["parts"][0]["text"]
        raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text.strip())
        raw_text = re.sub(r"\s*```$", "", raw_text.strip())
        data = json.loads(raw_text)

        energy = data.get("energy", 5)
        energy_bar = "🔥" * min(10, max(1, int(energy)))

        embed = styled_embed(
            title=f"🎭 Mood & Aesthetic: {song.title[:38]}",
            description=(
                f"👤 **{song.uploader or 'Unknown'}**\n"
                f"{Theme.SEPARATOR_THIN}\n\n"
                f"✨ **Vibe:** *\"{data.get('vibe')}\"*\n\n"
                f"🎭 **Mood Utama:** `{data.get('mood')}`\n"
                f"☕ **Cocok Untuk:** {data.get('scene')}\n"
                f"⚡ **Energy Level:** `{energy}/10` {energy_bar}"
            ),
            color=Theme.AI,
        )
        if song.thumbnail:
            embed.set_thumbnail(url=song.thumbnail)
        embed.set_footer(text=f"AI Musical Aesthetic Analyzer  •  {Theme.BRAND_NAME}")
        await interaction.followup.send(embed=embed)
    except Exception as e:
        logger.error(f"Gagal parse mood AI: {e}")
        await interaction.followup.send(
            "❌ Gagal menganalisis mood lagu.", ephemeral=True
        )


@bot.tree.command(name="dashboard", description="🌐 Link Web Dashboard & status real-time bot")
async def cmd_dashboard(interaction: discord.Interaction):
    """Menampilkan link dashboard web bot untuk melihat statistik & now playing."""
    port = os.getenv("PORT", "8080")
    web_url = os.getenv("DASHBOARD_URL", f"http://localhost:{port}")

    uptime_sec = (
        int(time.time() - bot.start_time) if hasattr(bot, "start_time") else 0
    )
    h = uptime_sec // 3600
    m = (uptime_sec % 3600) // 60

    embed = styled_embed(
        title="🌐 Rythm Live Web Dashboard",
        description=(
            f"Pantau status bot, visualizer pemutaran lagu, dan leaderboard aktivitas secara real-time langsung dari browser kamu!\n\n"
            f"🔗 **URL Dashboard:** [{web_url}]({web_url})\n\n"
            f"📊 **Status Sistem:**\n"
            f"• ⏱️ **Uptime:** `{h}h {m}m`\n"
            f"• 📶 **Ping:** `{round(bot.latency * 1000, 1)} ms`\n"
            f"• 🌐 **Server:** `{len(bot.guilds)}`\n"
            f"• 🔊 **Voice Room:** `{len(bot.voice_clients_dict)}`\n"
            f"• 🩺 **Health Check:** [{web_url}/health]({web_url}/health)"
        ),
        color=Theme.PRIMARY,
    )
    embed.set_footer(text=f"Akses melalui browser  •  {Theme.BRAND_NAME}")
    await interaction.response.send_message(embed=embed)


# ─── Slash Commands: Pomodoro Voice Companion ────────────────────────
@bot.tree.command(name="pomo-start", description="🍅 Mulai sesi Pomodoro (Fokus → Istirahat → Fokus...)")
@app_commands.describe(
    fokus="Durasi fokus dalam menit (default: 25, max: 120)",
    istirahat="Durasi istirahat pendek dalam menit (default: 5, max: 30)",
    istirahat_panjang="Durasi istirahat panjang setelah semua siklus (default: 15, max: 60)",
    siklus="Jumlah siklus fokus & istirahat (default: 4, max: 12)",
)
async def cmd_pomo_start(
    interaction: discord.Interaction,
    fokus: Optional[int] = 25,
    istirahat: Optional[int] = 5,
    istirahat_panjang: Optional[int] = 15,
    siklus: Optional[int] = 4,
):
    vc = await ensure_voice_connection(interaction)
    if not vc:
        return

    guild_id = interaction.guild.id

    # Cek jika sudah ada sesi aktif
    existing = bot.pomodoro.get_session(guild_id)
    if existing and existing.is_running:
        embed = styled_embed(
            title="⚠️ Sesi Sudah Aktif",
            description=(
                "Sudah ada sesi Pomodoro yang berjalan!\n\n"
                "💡 Gunakan `/pomo-stop` untuk menghentikan, atau `/pomo-status` untuk melihat progress."
            ),
            color=Theme.AI,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    fokus = max(1, min(120, fokus or 25))
    istirahat = max(1, min(30, istirahat or 5))
    istirahat_panjang = max(1, min(60, istirahat_panjang or 15))
    siklus = max(1, min(12, siklus or 4))

    session = bot.pomodoro.start_session(
        guild_id=guild_id,
        text_channel=interaction.channel,
        started_by=interaction.user,
        work_min=fokus,
        short_break_min=istirahat,
        long_break_min=istirahat_panjang,
        cycles=siklus,
    )

    total_work = fokus * siklus
    total_break = istirahat * (siklus - 1) + istirahat_panjang
    total_all = total_work + total_break

    embed = discord.Embed(
        title="",
        description=(
            f"### 🍅 Pomodoro Dimulai!\n"
            f"{Theme.SEPARATOR_THIN}\n\n"
            f"🔥 **Fokus:** `{fokus} menit` × {siklus} siklus\n"
            f"☕ **Istirahat Pendek:** `{istirahat} menit`\n"
            f"🌴 **Istirahat Panjang:** `{istirahat_panjang} menit` *(setelah siklus terakhir)*\n\n"
            f"⏱️ **Total estimasi:** `{total_all} menit` ({total_work}m fokus + {total_break}m istirahat)\n\n"
            f"🔔 Bot akan memutar bel notifikasi di voice channel setiap pergantian fase.\n"
            f"📊 Progress siklus akan otomatis di-update di chat."
        ),
        color=Theme.POMODORO_W,
    )
    embed.set_footer(text=f"/pomo-stop untuk berhenti  ·  /pomo-pause untuk jeda  •  🍅 Pomodoro Companion")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="pomo-stop", description="🛑 Hentikan sesi Pomodoro yang sedang berjalan")
async def cmd_pomo_stop(interaction: discord.Interaction):
    guild_id = interaction.guild.id
    summary = bot.pomodoro.stop_session(guild_id)

    if not summary:
        await interaction.response.send_message("ℹ️ Tidak ada sesi Pomodoro yang aktif.", ephemeral=True)
        return

    focus_min = summary["focus_seconds"] // 60
    completed = summary["completed"]

    embed = discord.Embed(
        title="",
        description=(
            f"### 🛑 Pomodoro Dihentikan\n"
            f"{Theme.SEPARATOR_THIN}\n\n"
            f"Sesi Pomodoro telah dihentikan.\n\n"
            f"📊 **Ringkasan:**\n"
            f"✅ Siklus fokus selesai: **{completed}**\n"
            f"⏱️ Total fokus: **{focus_min} menit**"
        ),
        color=Theme.IDLE,
    )
    embed.set_footer(text="🍅 Pomodoro Companion")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="pomo-pause", description="⏸️ Jeda sesi Pomodoro sementara")
async def cmd_pomo_pause(interaction: discord.Interaction):
    guild_id = interaction.guild.id
    success = bot.pomodoro.pause_session(guild_id)

    if not success:
        session = bot.pomodoro.get_session(guild_id)
        if session and session.is_paused:
            await interaction.response.send_message("ℹ️ Sesi sudah dijeda. Gunakan `/pomo-resume` untuk melanjutkan.", ephemeral=True)
        else:
            await interaction.response.send_message("ℹ️ Tidak ada sesi Pomodoro yang aktif.", ephemeral=True)
        return

    session = bot.pomodoro.get_session(guild_id)
    remaining = session.remaining_seconds if session else 0
    m, s = divmod(remaining, 60)

    embed = discord.Embed(
        title="",
        description=(
            f"### ⏸️ Pomodoro Dijeda\n"
            f"{Theme.SEPARATOR_THIN}\n\n"
            f"Timer dihentikan sementara.\n"
            f"Sisa waktu: **`{m:02d}:{s:02d}`**\n\n"
            f"💡 Gunakan `/pomo-resume` untuk melanjutkan."
        ),
        color=Theme.AI,
    )
    embed.set_footer(text="🍅 Pomodoro Companion")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="pomo-resume", description="▶️ Lanjutkan sesi Pomodoro yang dijeda")
async def cmd_pomo_resume(interaction: discord.Interaction):
    guild_id = interaction.guild.id
    success = bot.pomodoro.resume_session(guild_id)

    if not success:
        session = bot.pomodoro.get_session(guild_id)
        if session and not session.is_paused:
            await interaction.response.send_message("ℹ️ Sesi tidak sedang dijeda.", ephemeral=True)
        else:
            await interaction.response.send_message("ℹ️ Tidak ada sesi Pomodoro yang aktif.", ephemeral=True)
        return

    session = bot.pomodoro.get_session(guild_id)
    remaining = session.remaining_seconds if session else 0
    m, s = divmod(remaining, 60)

    embed = discord.Embed(
        title="",
        description=(
            f"### ▶️ Pomodoro Dilanjutkan\n"
            f"{Theme.SEPARATOR_THIN}\n\n"
            f"Timer berjalan kembali!\n"
            f"Sisa waktu: **`{m:02d}:{s:02d}`**"
        ),
        color=Theme.SUCCESS,
    )
    embed.set_footer(text="🍅 Pomodoro Companion")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="pomo-status", description="📊 Cek progress dan sisa waktu Pomodoro")
async def cmd_pomo_status(interaction: discord.Interaction):
    guild_id = interaction.guild.id
    session = bot.pomodoro.get_session(guild_id)

    if not session or not session.is_running:
        await interaction.response.send_message("ℹ️ Tidak ada sesi Pomodoro yang aktif.", ephemeral=True)
        return

    embed = session._build_phase_embed()
    await interaction.response.send_message(embed=embed)


# ─── Slash Commands: Sleep Timer (Pengatur Waktu Tidur) ───────────────
async def handle_sleep_timer_trigger(session: SleepTimerSession):
    """Callback saat waktu sleep timer habis."""
    guild_id = session.guild_id
    vc = bot.get_guild_voice_client(guild_id)
    queue = bot.get_queue(guild_id)

    # 1. Hentikan musik & bersihkan antrean
    queue.manual_stopped = True
    queue.clear()
    if vc and (vc.is_playing() or vc.is_paused()):
        vc.stop()

    if vc and vc.channel:
        await update_voice_channel_status(vc.channel.id, None)
    await update_bot_presence(None)

    # 2. Tindakan: kick_user, leave, atau stop (tetap standby)
    user_kicked = False
    if session.action == "kick_user":
        try:
            guild = bot.get_guild(guild_id)
            member = None
            if guild:
                member = guild.get_member(session.started_by.id)
                if not member:
                    try:
                        member = await guild.fetch_member(session.started_by.id)
                    except Exception:
                        pass
            if not member and isinstance(session.started_by, discord.Member):
                member = session.started_by

            if member and member.voice and member.voice.channel:
                await member.move_to(None)
                user_kicked = True
        except discord.Forbidden:
            logger.warning(f"Bot tidak memiliki izin Move Members untuk mendisconnect {session.started_by.display_name}")
        except Exception as e:
            logger.warning(f"Gagal mendisconnect user dari voice: {e}")

        kick_status = (
            f"✅ **{session.started_by.display_name}** telah dikeluarkan dari voice channel agar baterai hemat & tidur tenang."
            if user_kicked
            else f"ℹ️ **{session.started_by.display_name}** sudah tidak berada di voice channel."
        )
        embed = discord.Embed(
            title="",
            description=(
                "### 🌙 Waktu Tidur Tiba (Sleep Timer Selesai)\n"
                f"{Theme.SEPARATOR_THIN}\n\n"
                f"Waktu tidur **{session.minutes} menit** telah tercapai.\n\n"
                "Musik telah dihentikan secara otomatis.\n"
                f"{kick_status}\n\n"
                "Bot tetap standby 24/7 di voice channel. Selamat tidur nyenyak! 💤✨"
            ),
            color=0x2C3E50,
        )
    elif session.action == "leave":
        # Hapus dari target_channels agar 24/7 reconnect loop tidak menyambungkan bot lagi
        bot.target_channels.pop(guild_id, None)
        bot.connected_since.pop(guild_id, None)
        bot.voice_clients_dict.pop(guild_id, None)
        if vc and vc.is_connected():
            await vc.disconnect()
        embed = discord.Embed(
            title="",
            description=(
                "### 🌙 Waktu Tidur Tiba (Sleep Timer Selesai)\n"
                f"{Theme.SEPARATOR_THIN}\n\n"
                f"Waktu tidur **{session.minutes} menit** telah tercapai.\n\n"
                "Musik dihentikan dan bot telah keluar dari voice channel.\n"
                "Selamat beristirahat dan tidur nyenyak! 💤✨"
            ),
            color=0x2C3E50,
        )
    else:
        embed = discord.Embed(
            title="",
            description=(
                "### 🌙 Waktu Tidur Tiba (Sleep Timer Selesai)\n"
                f"{Theme.SEPARATOR_THIN}\n\n"
                f"Waktu tidur **{session.minutes} menit** telah tercapai.\n\n"
                "Musik telah dihentikan secara otomatis.\n"
                "Bot tetap standby 24/7 di voice channel. Selamat tidur! 💤✨"
            ),
            color=0x2C3E50,
        )

    embed.set_footer(text=f"Sleep Timer  •  Diminta oleh {session.started_by.display_name}  •  {Theme.BRAND_NAME}")

    try:
        await session.text_channel.send(embed=embed)
    except Exception as e:
        logger.warning(f"Gagal mengirim notifikasi sleep timer: {e}")


async def _execute_sleeptimer(
    interaction: discord.Interaction,
    menit: Optional[int] = None,
    tindakan: Optional[app_commands.Choice[str]] = None,
):
    guild_id = interaction.guild.id
    if menit is None:
        current_session = bot.sleep_timer.get_session(guild_id)

        desc_lines = [
            "### 🌙 Pengatur Waktu Tidur (Sleep Timer)",
            Theme.SEPARATOR,
            "Atur timer otomatis agar musik berhenti dan/atau akunmu disconnect dari voice saat tidur lelap.\n",
        ]
        if current_session and current_session.is_active:
            desc_lines.append(
                f"🟢 **Timer Sedang Aktif!**\n"
                f"Sisa waktu: **`{current_session.remaining_str}`**\n"
                f"Tindakan: `{current_session.action}`\n\n"
                "Pilih waktu baru di bawah atau tekan tombol merah untuk membatalkan."
            )
        else:
            desc_lines.append(
                "Pilih durasi waktu dan tindakan yang kamu inginkan dari menu di bawah:"
            )

        embed = discord.Embed(
            title="",
            description="\n".join(desc_lines),
            color=0x34495E,
        )

        async def on_set(select_inter: discord.Interaction, minutes: int, action: str, view_inst):
            session = bot.sleep_timer.start_timer(
                guild_id=guild_id,
                minutes=minutes,
                action=action,
                text_channel=interaction.channel,
                started_by=interaction.user,
                on_trigger_callback=handle_sleep_timer_trigger,
            )
            action_desc = "Stop musik & disconnect saya dari voice" if action == "kick_user" else ("Bot keluar voice" if action == "leave" else "Hanya stop musik")
            res_embed = styled_embed(
                title="🌙 Sleep Timer Berhasil Dipasang!",
                description=(
                    f"⏱️ **Durasi:** `{minutes} menit`\n"
                    f"🎯 **Tindakan:** `{action_desc}`\n"
                    f"⌛ **Selesai dalam:** `{session.remaining_str}`\n\n"
                    f"Selamat beristirahat dan tidur nyenyak! 💤✨"
                ),
                color=Theme.SUCCESS,
            )
            await select_inter.response.edit_message(embed=res_embed, view=view_inst)

        async def on_cancel(cancel_inter: discord.Interaction, view_inst):
            bot.sleep_timer.cancel_timer(guild_id)
            res_embed = styled_embed(
                title="🛑 Sleep Timer Dibatalkan",
                description="Timer tidur telah dimatikan. Musik akan terus berputar secara normal.",
                color=Theme.INFO,
            )
            await cancel_inter.response.edit_message(embed=res_embed, view=view_inst)

        view = SleepTimerSelectView(interaction.user, current_session, on_set, on_cancel)
        await interaction.response.send_message(embed=embed, view=view)
        return

    action_val = tindakan.value if tindakan else "kick_user"

    if menit < 1 or menit > 360:
        await interaction.response.send_message("❌ Durasi harus antara 1 sampai 360 menit (maksimal 6 jam)!", ephemeral=True)
        return

    session = bot.sleep_timer.start_timer(
        guild_id=guild_id,
        minutes=menit,
        action=action_val,
        text_channel=interaction.channel,
        started_by=interaction.user,
        on_trigger_callback=handle_sleep_timer_trigger,
    )

    if action_val == "kick_user":
        action_text = "Hentikan musik & Disconnect saya dari Voice"
    elif action_val == "leave":
        action_text = "Hentikan musik & Keluar Voice"
    else:
        action_text = "Hentikan musik (Standby 24/7)"

    embed = discord.Embed(
        title="",
        description=(
            "### 🌙 Sleep Timer Diaktifkan\n"
            f"{Theme.SEPARATOR_THIN}\n\n"
            f"⏱️ **Durasi:** `{menit} menit` (berakhir dalam `{session.remaining_str}`)\n"
            f"🎯 **Tindakan:** `{action_text}`\n\n"
            f"💡 *Gunakan `/sleep-cancel` jika ingin membatalkan timer kapan saja.*"
        ),
        color=0x34495E,
    )
    embed.set_footer(text=f"Diminta oleh {interaction.user.display_name}  •  {Theme.BRAND_NAME}")
    await interaction.response.send_message(embed=embed)


async def _execute_sleeptimer_cancel(interaction: discord.Interaction):
    guild_id = interaction.guild.id
    cancelled = bot.sleep_timer.cancel_timer(guild_id)

    if not cancelled:
        await interaction.response.send_message("ℹ️ Tidak ada Sleep Timer yang sedang aktif.", ephemeral=True)
        return

    embed = styled_embed(
        title="🛑 Sleep Timer Dibatalkan",
        description=f"Sleep timer ({cancelled.minutes} menit) telah dibatalkan. Musik akan tetap berputar normal.",
        color=Theme.IDLE,
    )
    await interaction.response.send_message(embed=embed)


async def _execute_sleeptimer_status(interaction: discord.Interaction):
    guild_id = interaction.guild.id
    session = bot.sleep_timer.get_session(guild_id)

    if not session:
        await interaction.response.send_message("ℹ️ Tidak ada Sleep Timer yang sedang aktif saat ini.", ephemeral=True)
        return

    if session.action == "kick_user":
        action_text = f"Hentikan musik & Disconnect {session.started_by.display_name} dari Voice"
    elif session.action == "leave":
        action_text = "Hentikan musik & Keluar Voice Channel"
    else:
        action_text = "Hentikan musik (Standby 24/7)"
    embed = discord.Embed(
        title="",
        description=(
            "### 🌙 Status Sleep Timer\n"
            f"{Theme.SEPARATOR_THIN}\n\n"
            f"⏱️ **Sisa Waktu:** `{session.remaining_str}`\n"
            f"⏳ **Total Durasi:** `{session.minutes} menit`\n"
            f"🎯 **Tindakan:** `{action_text}`\n"
            f"👤 **Dipasang oleh:** {session.started_by.mention}"
        ),
        color=0x34495E,
    )
    embed.set_footer(text=Theme.BRAND_NAME)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="sleeptimer", description="🌙 Pasang timer tidur untuk mematikan musik secara otomatis")
@app_commands.describe(
    menit="Durasi waktu dalam menit (kosongkan untuk membuka menu pilihan durasi)",
    tindakan="Tindakan saat waktu habis: stop musik, disconnect saya dari voice, atau bot keluar voice",
)
@app_commands.choices(
    tindakan=[
        app_commands.Choice(name="💤 Hentikan musik & disconnect saya dari voice", value="kick_user"),
        app_commands.Choice(name="⏹️ Hentikan musik saja (bot tetap standby 24/7)", value="stop"),
        app_commands.Choice(name="👋 Hentikan musik & bot keluar dari voice", value="leave"),
    ]
)
async def cmd_sleeptimer(
    interaction: discord.Interaction,
    menit: Optional[int] = None,
    tindakan: Optional[app_commands.Choice[str]] = None,
):
    await _execute_sleeptimer(interaction, menit, tindakan)


@bot.tree.command(name="sleep", description="🌙 Pasang timer tidur otomatis (stop musik / disconnect kamu saat tidur)")
@app_commands.describe(
    menit="Durasi waktu dalam menit (kosongkan untuk membuka menu pilihan durasi)",
    tindakan="Tindakan saat waktu habis: stop musik, disconnect saya dari voice, atau bot keluar voice",
)
@app_commands.choices(
    tindakan=[
        app_commands.Choice(name="💤 Hentikan musik & disconnect saya dari voice", value="kick_user"),
        app_commands.Choice(name="⏹️ Hentikan musik saja (bot tetap standby 24/7)", value="stop"),
        app_commands.Choice(name="👋 Hentikan musik & bot keluar dari voice", value="leave"),
    ]
)
async def cmd_sleep(
    interaction: discord.Interaction,
    menit: Optional[int] = None,
    tindakan: Optional[app_commands.Choice[str]] = None,
):
    await _execute_sleeptimer(interaction, menit, tindakan)


@bot.tree.command(name="sleep-cancel", description="🛑 Batalkan sleep timer yang sedang berjalan")
async def cmd_sleep_cancel(interaction: discord.Interaction):
    await _execute_sleeptimer_cancel(interaction)


@bot.tree.command(name="sleep-status", description="📊 Cek sisa waktu sleep timer aktif")
async def cmd_sleep_status(interaction: discord.Interaction):
    await _execute_sleeptimer_status(interaction)


@bot.tree.command(name="sleeptimer-cancel", description="🛑 Batalkan sleep timer yang sedang berjalan")
async def cmd_sleeptimer_cancel(interaction: discord.Interaction):
    await _execute_sleeptimer_cancel(interaction)


@bot.tree.command(name="sleeptimer-status", description="📊 Cek sisa waktu sleep timer aktif")
async def cmd_sleeptimer_status(interaction: discord.Interaction):
    await _execute_sleeptimer_status(interaction)


@bot.tree.command(name="sync", description="⚡ Sinkronisasi ulang & bersihkan duplikasi slash commands")
async def cmd_sync(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message("❌ Hanya dapat digunakan di dalam server.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    try:
        # 1. Hapus guild-specific commands agar tidak duplikat dengan global commands
        bot.tree.clear_commands(guild=interaction.guild)
        await bot.tree.sync(guild=interaction.guild)

        # 2. Sinkronkan global commands
        synced = await bot.tree.sync()
        await interaction.followup.send(
            f"⚡ **Berhasil membersihkan duplikasi slash commands dan menyinkronkan {len(synced)} commands!**\n"
            f"Jika di aplikasi Discord masih terlihat dobel, tekan `Ctrl + R` (Discord Desktop) atau restart aplikasi Discord untuk refresh cache.",
            ephemeral=True,
        )
    except Exception as e:
        await interaction.followup.send(f"❌ Gagal sinkronisasi: `{e}`", ephemeral=True)


# ─── Slash Commands: Voice Activity Tracker & Leaderboard ────────────
UNLIMITED_VOICE_USERS = {1437515924772229282}  # User ID dengan tampilan durasi Unlimited

@bot.tree.command(name="voicetop", description="🏆 Papan peringkat member teraktif di voice channel")
@app_commands.describe(limit="Jumlah member yang ditampilkan (default: 10)")
async def cmd_voicetop(interaction: discord.Interaction, limit: Optional[int] = 10):
    limit = max(1, min(25, limit))
    rows = await database.get_top_users(interaction.guild.id, limit)

    if not rows:
        await interaction.response.send_message("📊 Belum ada data aktivitas voice yang tercatat.", ephemeral=True)
        return

    embed = discord.Embed(
        title="",
        description=(
            f"### 🏆 Leaderboard Voice Channel\n"
            f"{Theme.SEPARATOR_THIN}\n"
            f"Akumulasi waktu voice member di **{interaction.guild.name}**:\n"
        ),
        color=Theme.LEADERBOARD,
    )

    medals = ["🥇", "🥈", "🥉"]
    lb_lines = []
    for i, (user_id, total_sec, today_sec) in enumerate(rows):
        member = interaction.guild.get_member(user_id)
        name = member.display_name if member else f"User {user_id}"
        badge = medals[i] if i < 3 else f"`#{i+1}`"

        total_fmt = "♾️ Unlimited" if user_id in UNLIMITED_VOICE_USERS else format_duration(total_sec)
        today_fmt = format_duration(today_sec)

        # Cek apakah member sedang berada di voice channel saat ini
        is_online_voice = member and member.voice and member.voice.channel is not None
        status_tag = "🟢 `Di Voice`" if is_online_voice else "⚪ `Offline`"

        lb_lines.append(f"{badge} **{name}** · {status_tag}\n  ⏱️ Total: `{total_fmt}` · Hari ini: `{today_fmt}`")

    add_safe_fields(embed, name="🏆 Peringkat", lines=lb_lines, max_chars=950, inline=False)
    embed.set_footer(text=f"Papan peringkat akumulasi  •  {Theme.BRAND_NAME}")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="voicereset", description="🧹 Reset data leaderboard voice channel server ini (Admin)")
@app_commands.default_permissions(administrator=True)
async def cmd_voicereset(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator:
        await interaction.response.send_message("❌ Hanya Administrator yang dapat mereset leaderboard!", ephemeral=True)
        return

    await database.reset_guild_stats(interaction.guild.id)
    embed = styled_embed(
        title="🧹 Leaderboard Berhasil Direset",
        description=f"Semua catatan waktu voice di server **{interaction.guild.name}** telah dikosongkan.",
        color=Theme.SUCCESS,
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="voicetime", description="⏱️ Cek durasi waktu kamu atau member lain di voice channel")
@app_commands.describe(member="Member yang ingin dicek (default: kamu sendiri)")
async def cmd_voicetime(interaction: discord.Interaction, member: Optional[discord.Member] = None):
    target = member or interaction.user
    stats = await database.get_user_stats(target.id, interaction.guild.id)

    if not stats:
        await interaction.response.send_message(
            f"ℹ️ Belum ada catatan aktivitas voice untuk **{target.display_name}**.",
            ephemeral=True,
        )
        return

    embed = discord.Embed(
        title="",
        description=(
            f"### ⏱️ Statistik Voice — {target.display_name}\n"
            f"{Theme.SEPARATOR_THIN}"
        ),
        color=Theme.INFO,
    )
    embed.set_thumbnail(url=target.display_avatar.url)
    embed.add_field(name="🏆 Peringkat", value=f"**#{stats['rank']}**", inline=True)
    total_display = "♾️ Unlimited" if target.id in UNLIMITED_VOICE_USERS else format_duration(stats['total_seconds'])
    embed.add_field(name="⏳ Total", value=f"**{total_display}**", inline=True)
    embed.add_field(name="📅 Hari Ini", value=f"**{format_duration(stats['today_seconds'])}**", inline=True)
    embed.set_footer(text=Theme.BRAND_NAME)

    await interaction.response.send_message(embed=embed)


# ─── Slash Commands: Channel Management & 24/7 Keep-Online ───────────
@bot.tree.command(name="join", description="🎙️ Bot join ke voice channel kamu dan standby 24/7 (AutoPlay)")
async def cmd_join(interaction: discord.Interaction):
    vc = await ensure_voice_connection(interaction)
    if vc:
        guild_id = interaction.guild.id
        queue = bot.get_queue(guild_id)
        queue.text_channel = interaction.channel
        queue.manual_stopped = False

        started_autoplay = False
        if queue.autoplay and not vc.is_playing() and not vc.is_paused() and not queue.queue:
            asyncio.create_task(handle_autoplay(guild_id))
            started_autoplay = True

        embed = discord.Embed(
            title="",
            description=(
                f"### 🎙️ Voice Online 24/7\n"
                f"{Theme.SEPARATOR_THIN}\n"
                f"Terhubung ke **{vc.channel.name}**\n"
                f"Auto-reconnect aktif — bot tetap online!"
            ),
            color=Theme.SUCCESS,
        )
        if started_autoplay:
            embed.add_field(
                name="📻 AutoPlay",
                value="Sedang memuat musik rekomendasi otomatis...",
                inline=False,
            )
        embed.set_footer(text=f"/autoplay on/off · /leave untuk keluar  •  {Theme.BRAND_NAME}")
        await interaction.response.send_message(embed=embed)


@bot.tree.command(name="leave", description="👋 Bot keluar dari voice channel")
async def cmd_leave(interaction: discord.Interaction):
    vc = await check_same_voice_channel(interaction)
    if not vc:
        return

    guild_id = interaction.guild.id

    # Hapus dari auto-reconnect tracking & database 24/7
    bot.target_channels.pop(guild_id, None)
    bot.connected_since.pop(guild_id, None)
    bot.voice_clients_dict.pop(guild_id, None)
    bot.reconnect_attempts.pop(guild_id, None)
    asyncio.create_task(database.remove_247_channel(guild_id))

    # Stop pomodoro & musik jika ada
    bot.pomodoro.stop_session(guild_id)
    bot.get_queue(guild_id).clear()

    if vc and vc.channel:
        await update_voice_channel_status(vc.channel.id, None)
    await update_bot_presence(None)

    await vc.disconnect()
    await interaction.response.send_message("👋 Bot telah keluar dari voice channel.")


@bot.tree.command(name="status", description="📊 Cek status bot, uptime, latency, dan queue")
async def cmd_status(interaction: discord.Interaction):
    guild_id = interaction.guild.id
    vc = bot.get_guild_voice_client(guild_id)
    queue = bot.get_queue(guild_id)

    is_online = vc and vc.is_connected()
    embed = discord.Embed(
        title="",
        description=(
            f"### 📊 Status Bot\n"
            f"{Theme.SEPARATOR_THIN}"
        ),
        color=Theme.SUCCESS if is_online else Theme.IDLE,
    )
    embed.add_field(name="🏎️ Ping", value=f"`{round(bot.latency * 1000)}ms`", inline=True)

    if is_online:
        since = bot.connected_since.get(guild_id)
        if since:
            uptime = datetime.now(timezone.utc) - since
            h, rem = divmod(int(uptime.total_seconds()), 3600)
            m, s = divmod(rem, 60)
            uptime_str = f"`{h}h {m}m {s}s`"
        else:
            uptime_str = "`Baru saja`"

        embed.add_field(name="🟢 Voice", value="Online 24/7", inline=True)
        embed.add_field(name="📡 Channel", value=vc.channel.mention, inline=True)
        embed.add_field(name="⏱️ Uptime", value=uptime_str, inline=True)
        music_status = "▶️ Memutar" if vc.is_playing() else ("⏸️ Dijeda" if vc.is_paused() else "⏹️ Idle")
        embed.add_field(name="🎵 Musik", value=music_status, inline=True)
        embed.add_field(name="📜 Antrean", value=f"`{len(queue.queue)} lagu`", inline=True)
    else:
        embed.add_field(name="🔴 Voice", value="Offline", inline=True)

    embed.set_footer(text=Theme.BRAND_NAME)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="voicestatus", description="📝 Atur teks status yang tampil di bawah nama Voice Channel")
@app_commands.describe(teks="Teks status voice channel (kosongkan untuk membersihkan/reset)")
async def cmd_voicestatus(interaction: discord.Interaction, teks: Optional[str] = None):
    vc = bot.get_guild_voice_client(interaction.guild.id)
    channel = None
    if vc and vc.channel:
        channel = vc.channel
    elif interaction.user.voice and interaction.user.voice.channel:
        channel = interaction.user.voice.channel
    else:
        await interaction.response.send_message("❌ Kamu atau bot harus berada di voice channel terlebih dahulu!", ephemeral=True)
        return

    await update_voice_channel_status(channel.id, teks)
    if teks:
        await interaction.response.send_message(f"✅ Status Voice Channel **{channel.name}** berhasil diatur ke:\n> 💬 **{teks}**")
    else:
        await interaction.response.send_message(f"🧹 Status Voice Channel **{channel.name}** telah dibersihkan.")


# ─── Slash Commands: Log Hapus & Edit Pesan ──────────────────────────
loghapus_group = app_commands.Group(
    name="loghapus",
    description="🗑️ Kelola log otomatis pesan yang dihapus & diedit di server",
    default_permissions=discord.Permissions(manage_guild=True),
)


@loghapus_group.command(name="set", description="📌 Aktifkan dan pilih channel tujuan log hapus pesan")
@app_commands.describe(
    channel="Channel teks tujuan pengiriman log (misal: #log-delete)",
    tag_penghapus="Kirim tag '@user hayo hapus apa 👀' di channel tempat pesan dihapus? (default: Ya)",
    log_edit="Juga catat pesan yang diedit Sebelum -> Sesudah? (default: Ya)",
    abaikan_bot="Abaikan pesan dari bot agar log tidak penuh spam? (default: Ya)",
)
async def loghapus_set(
    interaction: discord.Interaction,
    channel: Union[discord.TextChannel, discord.VoiceChannel],
    tag_penghapus: bool = True,
    log_edit: bool = True,
    abaikan_bot: bool = True,
):
    if not interaction.guild or not _has_log_admin_perm(interaction.user):
        await interaction.response.send_message(
            "❌ Hanya Admin atau pemilik izin `Manage Server` yang dapat mengatur log pesan.",
            ephemeral=True,
        )
        return

    err = _validate_log_channel(interaction.guild, channel)
    if err:
        await interaction.response.send_message(err, ephemeral=True)
        return

    await bot.msg_logger.set_config(
        guild_id=interaction.guild.id,
        log_channel_id=channel.id,
        log_edits=log_edit,
        ignore_bots=abaikan_bot,
        tag_on_delete=tag_penghapus,
    )

    embed = styled_embed(
        title="✅ Log Hapus Pesan Aktif",
        description=(
            f"Seluruh pesan yang dihapus di server **{interaction.guild.name}** akan otomatis dicatat ke {channel.mention}.\n\n"
            f"• **Tag 'hayo hapus apa':** `{'Aktif' if tag_penghapus else 'Mati'}`\n"
            f"• **Log Edit Pesan:** `{'Aktif' if log_edit else 'Mati'}`\n"
            f"• **Abaikan Pesan Bot:** `{'Ya' if abaikan_bot else 'Tidak'}`\n"
            f"• **Cache Persisten:** `Aktif (RAM + SQLite)`"
        ),
        color=Theme.SUCCESS,
    )
    await interaction.response.send_message(embed=embed)


@loghapus_group.command(name="status", description="📊 Cek konfigurasi log hapus pesan di server ini")
async def loghapus_status(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message("❌ Hanya dapat digunakan di dalam server.", ephemeral=True)
        return
    await interaction.response.send_message(
        embed=_build_log_status_embed(interaction.guild, bot.msg_logger),
        ephemeral=True,
    )


@loghapus_group.command(name="off", description="⏹️ Matikan pencatatan log hapus pesan di server ini")
async def loghapus_off(interaction: discord.Interaction):
    if not interaction.guild or not _has_log_admin_perm(interaction.user):
        await interaction.response.send_message(
            "❌ Hanya Admin atau pemilik izin `Manage Server` yang dapat mematikan log pesan.",
            ephemeral=True,
        )
        return

    disabled = await bot.msg_logger.disable_config(interaction.guild.id)
    if disabled:
        embed = styled_embed(
            title="⏹️ Log Hapus Pesan Dimatikan",
            description="Bot tidak lagi mencatat pesan yang dihapus/diedit di server ini.",
            color=Theme.IDLE,
        )
    else:
        embed = styled_embed(
            title="ℹ️ Sudah Nonaktif",
            description="Fitur log hapus pesan memang belum aktif di server ini.",
            color=Theme.INFO,
        )
    await interaction.response.send_message(embed=embed, ephemeral=True)


@loghapus_group.command(name="test", description="🧪 Kirim contoh pesan tes ke channel log yang aktif")
async def loghapus_test(interaction: discord.Interaction):
    if not interaction.guild or not _has_log_admin_perm(interaction.user):
        await interaction.response.send_message(
            "❌ Hanya Admin atau pemilik izin `Manage Server` yang dapat menjalankan tes log.",
            ephemeral=True,
        )
        return

    cfg = bot.msg_logger.get_config(interaction.guild.id)
    if not cfg:
        await interaction.response.send_message(
            "⚠️ Log hapus pesan belum dikonfigurasi. Jalankan `/loghapus set` terlebih dahulu.",
            ephemeral=True,
        )
        return

    target_ch = interaction.guild.get_channel(cfg["log_channel_id"])
    if not isinstance(target_ch, (discord.TextChannel, discord.VoiceChannel)):
        await interaction.response.send_message("❌ Channel log tidak ditemukan atau sudah dihapus.", ephemeral=True)
        return

    err = _validate_log_channel(interaction.guild, target_ch)
    if err:
        await interaction.response.send_message(err, ephemeral=True)
        return

    test_embed = styled_embed(
        title="🧪 Tes Log Hapus Pesan Berhasil",
        description=(
            f"Channel {target_ch.mention} siap menerima log pesan yang dihapus & diedit.\n"
            f"**Dites oleh:** {interaction.user.mention}"
        ),
        color=Theme.INFO,
    )
    await target_ch.send(embed=test_embed)
    await interaction.response.send_message(f"✅ Pesan tes berhasil dikirim ke {target_ch.mention}!", ephemeral=True)


bot.tree.add_command(loghapus_group)


# ─── Slash Commands: Channel Mirroring via Webhook ───────────────────
mirror_group = app_commands.Group(
    name="mirror",
    description="🪞 Mirror chat & lampiran real-time antar channel via Webhook",
    default_permissions=discord.Permissions(manage_guild=True),
)


async def mirror_id_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> List[app_commands.Choice[int]]:
    if not interaction.guild:
        return []
    mirrors = bot.mirror_manager.get_guild_mirrors(interaction.guild.id)
    choices: List[app_commands.Choice[int]] = []
    for m in mirrors:
        src_ch = bot.get_channel(m["source_channel_id"])
        tgt_ch = bot.get_channel(m["target_channel_id"])
        src_name = f"#{src_ch.name}" if src_ch else str(m["source_channel_id"])
        tgt_name = f"#{tgt_ch.name}" if tgt_ch else str(m["target_channel_id"])
        state_icon = "🟢" if m["enabled"] else "⏸️"
        label = f"#{m['id']} {state_icon} {src_name} -> {tgt_name}"[:100]
        if not current or current.lower() in label.lower():
            choices.append(app_commands.Choice(name=label, value=m["id"]))
    return choices[:25]


@mirror_group.command(name="add", description="📌 Buat jalur mirror chat real-time dari channel sumber ke tujuan via Webhook")
@app_commands.describe(
    sumber="Channel asal di server ini (opsional jika pakai sumber_id lintas server)",
    tujuan="Channel tujuan mirror di server ini (opsional jika pakai tujuan_id lintas server)",
    abaikan_bot="Abaikan pesan dari bot & webhook lain? (default: Ya)",
    tampilkan_asal="Tampilkan nama #channel asal di samping nama pengirim? (default: Tidak)",
    sumber_id="Opsional: ID Channel sumber jika ingin mirror dari server lain",
    tujuan_id="Opsional: ID Channel tujuan jika ingin mirror ke server lain",
)
async def mirror_add(
    interaction: discord.Interaction,
    sumber: Optional[Union[discord.TextChannel, discord.VoiceChannel]] = None,
    tujuan: Optional[Union[discord.TextChannel, discord.VoiceChannel]] = None,
    abaikan_bot: bool = True,
    tampilkan_asal: bool = False,
    sumber_id: Optional[str] = None,
    tujuan_id: Optional[str] = None,
):
    if not interaction.guild or not _has_log_admin_perm(interaction.user):
        await interaction.response.send_message(
            "❌ Hanya Admin atau pemilik izin `Manage Server` yang dapat mengatur mirror channel.",
            ephemeral=True,
        )
        return

    src_ch = _resolve_mirror_channel(bot, sumber, sumber_id)
    tgt_ch = _resolve_mirror_channel(bot, tujuan, tujuan_id)
    if not src_ch or not tgt_ch:
        await interaction.response.send_message(
            "❌ Tentukan channel `sumber` dan `tujuan` (atau isi `sumber_id` / `tujuan_id` yang valid).",
            ephemeral=True,
        )
        return

    err = _validate_mirror_pair(bot, interaction.user, src_ch, tgt_ch)
    if err:
        await interaction.response.send_message(err, ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    try:
        mirror_id = await bot.mirror_manager.add_mirror(
            source_channel=src_ch,
            target_channel=tgt_ch,
            ignore_bots=abaikan_bot,
            show_source=tampilkan_asal,
            created_by=interaction.user.id,
        )
    except Exception as e:
        await interaction.followup.send(f"❌ Gagal membuat Webhook di {tgt_ch.mention}: `{e}`", ephemeral=True)
        return

    embed = styled_embed(
        title="🪞 Channel Mirroring Aktif!",
        description=(
            f"Pesan & lampiran dari {src_ch.mention} kini otomatis dicerminkan ke {tgt_ch.mention} via **Webhook**.\n\n"
            f"• **ID Mirror:** `#{mirror_id}`\n"
            f"• **Abaikan Bot:** `{'Ya' if abaikan_bot else 'Tidak'}`\n"
            f"• **Tag Channel Asal:** `{'Ya' if tampilkan_asal else 'Tidak'}`\n"
            f"• **Balasan (Reply) & File:** `Ikut diteruskan permanen`"
        ),
        color=Theme.SUCCESS,
    )
    await interaction.followup.send(embed=embed, ephemeral=True)


@mirror_group.command(name="list", description="📋 Lihat daftar seluruh channel mirror di server ini")
async def mirror_list(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message("❌ Hanya dapat digunakan di dalam server.", ephemeral=True)
        return
    await interaction.response.send_message(
        embed=_build_mirror_list_embed(bot, interaction.guild, bot.mirror_manager),
        ephemeral=True,
    )


@mirror_group.command(name="toggle", description="⏯️ Jeda atau aktifkan kembali aturan mirror tertentu")
@app_commands.describe(mirror_id="Pilih aturan mirror yang ingin dijeda/diaktifkan")
@app_commands.autocomplete(mirror_id=mirror_id_autocomplete)
async def mirror_toggle(interaction: discord.Interaction, mirror_id: int):
    if not interaction.guild or not _has_log_admin_perm(interaction.user):
        await interaction.response.send_message("❌ Hanya Admin / `Manage Server`.", ephemeral=True)
        return

    cfg = bot.mirror_manager.mirrors_by_id.get(mirror_id)
    if not cfg or (cfg["source_guild_id"] != interaction.guild.id and cfg["target_guild_id"] != interaction.guild.id):
        await interaction.response.send_message(f"❌ Mirror ID `#{mirror_id}` tidak ditemukan di server ini.", ephemeral=True)
        return

    new_state = await bot.mirror_manager.toggle_mirror(mirror_id)
    state_str = "🟢 **Diaktifkan kembali**" if new_state else "⏸️ **Dijeda sementara**"
    await interaction.response.send_message(f"{state_str} untuk Mirror **#{mirror_id}**.", ephemeral=True)


@mirror_group.command(name="remove", description="🗑️ Hapus aturan mirror channel secara permanen")
@app_commands.describe(mirror_id="Pilih aturan mirror yang ingin dihapus")
@app_commands.autocomplete(mirror_id=mirror_id_autocomplete)
async def mirror_remove(interaction: discord.Interaction, mirror_id: int):
    if not interaction.guild or not _has_log_admin_perm(interaction.user):
        await interaction.response.send_message("❌ Hanya Admin / `Manage Server`.", ephemeral=True)
        return

    cfg = bot.mirror_manager.mirrors_by_id.get(mirror_id)
    if not cfg or (cfg["source_guild_id"] != interaction.guild.id and cfg["target_guild_id"] != interaction.guild.id):
        await interaction.response.send_message(f"❌ Mirror ID `#{mirror_id}` tidak ditemukan di server ini.", ephemeral=True)
        return

    await bot.mirror_manager.remove_mirror(mirror_id)
    await interaction.response.send_message(f"🗑️ Aturan Mirror **#{mirror_id}** berhasil dihapus.", ephemeral=True)


bot.tree.add_command(mirror_group)


# ─── Slash Commands: Log Durasi Voice Channel (Khusus Admin) ─────────
voicelog_group = app_commands.Group(
    name="voicelog",
    description="🔐 Log durasi naik/turun member di voice channel tertentu (Khusus Admin)",
    default_permissions=discord.Permissions(administrator=True),
)


@voicelog_group.command(
    name="set",
    description="📌 Aktifkan log durasi voice tertentu ke chat khusus Admin",
)
@app_commands.describe(
    voice="Voice/Stage channel yang ingin dipantau durasinya (kosongkan jika pakai pantau_semua)",
    channel_log="Channel chat tujuan log (kosongkan agar bot membuat #🔒log-voice-admin privat otomatis)",
    kunci_admin="Kunci channel_log agar @everyone tidak bisa melihatnya? (default: Ya jika buat baru)",
    pantau_semua="Pantau semua voice channel di server kecuali AFK? (default: Tidak)",
    log_masuk="Catat juga saat member naik (🟢), selain saat turun + durasi (🔴)? (default: Ya)",
    abaikan_bot="Abaikan akun bot? (default: Ya)",
    live_panel="Tampilkan 1 pesan Live Monitor auto-update (anti rate-limit) di channel log? (default: Ya)",
)
async def voicelog_set(
    interaction: discord.Interaction,
    voice: Optional[Union[discord.VoiceChannel, discord.StageChannel]] = None,
    channel_log: Optional[discord.TextChannel] = None,
    kunci_admin: Optional[bool] = None,
    pantau_semua: bool = False,
    log_masuk: bool = True,
    abaikan_bot: bool = True,
    live_panel: bool = True,
):
    if not interaction.guild or not _is_strict_admin(interaction.user):
        await interaction.response.send_message(
            "❌ Perintah ini hanya dapat digunakan oleh **Admin / Pemilik Server**.",
            ephemeral=True,
        )
        return

    guild = interaction.guild
    if not guild.me:
        await interaction.response.send_message("❌ Tidak dapat memverifikasi izin bot.", ephemeral=True)
        return

    # Jika voice tidak dipilih & tidak pantau_semua, cek voice channel tempat admin sedang berada / target lama
    existing_targets = bot.voice_logger.get_watched_channels(guild.id)
    if voice is None and not pantau_semua and not existing_targets:
        if isinstance(interaction.user, discord.Member) and interaction.user.voice and interaction.user.voice.channel:
            voice = interaction.user.voice.channel
        else:
            await interaction.response.send_message(
                "⚠️ Pilih parameter `voice:#nama-voice` yang ingin dipantau (atau aktifkan `pantau_semua:True`).",
                ephemeral=True,
            )
            return

    await interaction.response.defer(ephemeral=True)

    created_new = False
    locked_now = False
    if channel_log is None:
        # Cari dulu apakah channel log privat sudah ada agar tidak buat ganda
        existing_cfg = bot.voice_logger.get_config(guild.id)
        if existing_cfg:
            prev_ch = guild.get_channel(existing_cfg["log_channel_id"])
            if isinstance(prev_ch, discord.TextChannel):
                channel_log = prev_ch

        if channel_log is None:
            if not guild.me.guild_permissions.manage_channels:
                await interaction.followup.send(
                    "❌ Bot butuh izin **`Manage Channels`** untuk membuat `#🔒log-voice-admin` otomatis, "
                    "atau silakan buat channel privat sendiri lalu pilih di parameter `channel_log`.",
                    ephemeral=True,
                )
                return
            try:
                channel_log = await create_admin_only_log_channel(guild, actor=interaction.user)
                created_new = True
                locked_now = True
            except discord.HTTPException as e:
                await interaction.followup.send(f"❌ Gagal membuat channel log privat: `{e}`", ephemeral=True)
                return
    else:
        err = _validate_log_channel(guild, channel_log)
        if err:
            await interaction.followup.send(err, ephemeral=True)
            return
        if kunci_admin is True and not is_admin_only_channel(guild, channel_log):
            if not guild.me.guild_permissions.manage_channels:
                await interaction.followup.send(
                    f"❌ Bot butuh izin **`Manage Channels`** untuk mengunci {channel_log.mention} agar khusus Admin.",
                    ephemeral=True,
                )
                return
            await lock_channel_for_admin_only(guild, channel_log, actor=interaction.user)
            locked_now = True

    await bot.voice_logger.set_config(
        guild_id=guild.id,
        log_channel_id=channel_log.id,
        log_joins=log_masuk,
        ignore_bots=abaikan_bot,
        watch_all=pantau_semua,
        live_panel=live_panel,
    )

    seeded = 0
    if voice is not None:
        await bot.voice_logger.add_watch_channel(guild.id, voice.id)
        seeded += await bot.voice_logger.seed_channel_members(guild, voice)
    elif pantau_semua:
        for ch in list(guild.voice_channels) + list(guild.stage_channels):
            if bot.voice_logger.is_channel_watched(guild, ch):
                seeded += await bot.voice_logger.seed_channel_members(guild, ch)

    live_msg = None
    if live_panel:
        live_msg = await bot.voice_logger.refresh_live_panel(bot, guild.id, force=True)

    targets = bot.voice_logger.get_watched_channels(guild.id)
    if pantau_semua:
        target_label = "🌐 Semua Voice Channel (kecuali AFK)"
    else:
        target_label = ", ".join(
            (guild.get_channel(cid).mention if guild.get_channel(cid) else f"`#{cid}`")
            for cid in sorted(targets)
        )

    is_private = is_admin_only_channel(guild, channel_log)
    priv_note = (
        "🔐 **Terkunci Khusus Admin** (`@everyone` tidak dapat melihat channel ini)"
        if is_private
        else "⚠️ **Masih terlihat oleh member biasa** — jalankan `/voicelog lock` untuk mengunci channel ini khusus Admin."
    )
    created_note = " *(baru dibuat otomatis)*" if created_new else (" *(baru dikunci)*" if locked_now else "")
    seed_note = f"\n👥 **Member Sedang di Voice Saat Ini:** `{seeded} orang` langsung mulai dihitung durasinya." if seeded > 0 else ""
    live_note = (
        f"Aktif ([Buka Panel Ter-pin]({live_msg.jump_url}))"
        if live_msg
        else ("Aktif" if live_panel else "Mati")
    )

    embed = styled_embed(
        title="✅ Log Durasi Voice Channel Aktif",
        description=(
            f"📺 **Channel Log:** {channel_log.mention}{created_note}\n"
            f"🛡️ **Akses Channel:** {priv_note}\n"
            f"📡 **Live Monitor:** {live_note}\n"
            f"🔊 **Voice Dipantau:** {target_label}\n"
            f"📝 **Mode Log:** `{'Naik + Turun & Durasi' if log_masuk else 'Hanya Turun & Durasi'}`\n"
            f"🤖 **Abaikan Bot:** `{'Ya' if abaikan_bot else 'Tidak'}`"
            f"{seed_note}"
        ),
        color=Theme.SUCCESS,
    )
    await interaction.followup.send(embed=embed, ephemeral=True)


@voicelog_group.command(name="watch", description="➕ Tambah voice channel tertentu ke daftar pemantauan durasi")
@app_commands.describe(voice="Voice/Stage channel yang ingin ikut dipantau")
async def voicelog_watch(
    interaction: discord.Interaction,
    voice: Union[discord.VoiceChannel, discord.StageChannel],
):
    if not interaction.guild or not _is_strict_admin(interaction.user):
        await interaction.response.send_message("❌ Khusus **Admin / Pemilik Server**.", ephemeral=True)
        return
    cfg = bot.voice_logger.get_config(interaction.guild.id)
    if not cfg:
        await interaction.response.send_message(
            "⚠️ Aktifkan dulu via `/voicelog set voice:#nama-voice`.",
            ephemeral=True,
        )
        return

    await bot.voice_logger.add_watch_channel(interaction.guild.id, voice.id)
    seeded = await bot.voice_logger.seed_channel_members(interaction.guild, voice)
    await bot.voice_logger.refresh_live_panel(bot, interaction.guild.id, force=False)
    extra = f" (`{seeded} member` di room langsung mulai dicatat durasinya)" if seeded > 0 else ""
    await interaction.response.send_message(
        f"✅ Voice channel {voice.mention} ditambahkan ke daftar pantauan log durasi.{extra}",
        ephemeral=True,
    )


@voicelog_group.command(name="unwatch", description="➖ Hentikan pemantauan durasi untuk sebuah voice channel")
@app_commands.describe(voice="Voice/Stage channel yang ingin dihapus dari pantauan")
async def voicelog_unwatch(
    interaction: discord.Interaction,
    voice: Union[discord.VoiceChannel, discord.StageChannel],
):
    if not interaction.guild or not _is_strict_admin(interaction.user):
        await interaction.response.send_message("❌ Khusus **Admin / Pemilik Server**.", ephemeral=True)
        return
    removed = await bot.voice_logger.remove_watch_channel(interaction.guild.id, voice.id)
    if removed:
        await bot.voice_logger.refresh_live_panel(bot, interaction.guild.id, force=False)
        await interaction.response.send_message(
            f"🗑️ Voice channel {voice.mention} dihapus dari daftar pantauan.",
            ephemeral=True,
        )
    else:
        await interaction.response.send_message(
            f"ℹ️ {voice.mention} memang tidak ada di daftar pantauan.",
            ephemeral=True,
        )


@voicelog_group.command(name="lock", description="🔐 Kunci channel log voice yang aktif agar hanya Admin & Bot yang bisa baca")
async def voicelog_lock(interaction: discord.Interaction):
    if not interaction.guild or not _is_strict_admin(interaction.user):
        await interaction.response.send_message("❌ Khusus **Admin / Pemilik Server**.", ephemeral=True)
        return
    cfg = bot.voice_logger.get_config(interaction.guild.id)
    if not cfg:
        await interaction.response.send_message("⚠️ Belum ada konfigurasi `/voicelog set`.", ephemeral=True)
        return
    log_ch = interaction.guild.get_channel(cfg["log_channel_id"])
    if not isinstance(log_ch, discord.TextChannel):
        await interaction.response.send_message("❌ Channel log tidak ditemukan.", ephemeral=True)
        return
    if not interaction.guild.me or not interaction.guild.me.guild_permissions.manage_channels:
        await interaction.response.send_message("❌ Bot membutuhkan izin **`Manage Channels`** untuk mengunci channel.", ephemeral=True)
        return
    await lock_channel_for_admin_only(interaction.guild, log_ch, actor=interaction.user)
    await interaction.response.send_message(
        f"🔐 Channel {log_ch.mention} berhasil dikunci! Sekarang hanya **Admin & Bot** yang bisa mengaksesnya.",
        ephemeral=True,
    )


@voicelog_group.command(name="status", description="📊 Cek konfigurasi log durasi voice & daftar channel terpantau")
async def voicelog_status(interaction: discord.Interaction):
    if not interaction.guild or not _is_strict_admin(interaction.user):
        await interaction.response.send_message("❌ Khusus **Admin / Pemilik Server**.", ephemeral=True)
        return
    await interaction.response.send_message(
        embed=_build_voicelog_status_embed(interaction.guild, bot.voice_logger),
        ephemeral=True,
    )


@voicelog_group.command(name="live", description="📡 Kelola atau refresh panel Live Monitor Voice (event-driven + anti rate-limit)")
@app_commands.describe(aktif="Aktifkan/matikan Live Monitor (kosongkan untuk refresh & kirim ulang jika hilang)")
async def voicelog_live(
    interaction: discord.Interaction,
    aktif: Optional[bool] = None,
):
    if not interaction.guild or not _is_strict_admin(interaction.user):
        await interaction.response.send_message("❌ Khusus **Admin / Pemilik Server**.", ephemeral=True)
        return
    cfg = bot.voice_logger.get_config(interaction.guild.id)
    if not cfg:
        await interaction.response.send_message(
            "⚠️ Aktifkan dulu via `/voicelog set`.",
            ephemeral=True,
        )
        return

    if aktif is False:
        await bot.voice_logger.set_live_panel_enabled(interaction.guild.id, False)
        await interaction.response.send_message(
            "⏹️ Panel **Live Monitor Voice** dimatikan (log masuk/keluar tetap berjalan).",
            ephemeral=True,
        )
        return

    await interaction.response.defer(ephemeral=True)
    await bot.voice_logger.set_live_panel_enabled(interaction.guild.id, True)
    msg = await bot.voice_logger.refresh_live_panel(bot, interaction.guild.id, force=True)
    if msg:
        await interaction.followup.send(
            f"📡 Panel **Live Monitor Voice** aktif & ter-pin: {msg.jump_url}\n"
            f"*(Auto-update tiap ada perubahan + refresh 60 detik selama ada member online; 0 request API saat kosong).*",
            ephemeral=True,
        )
    else:
        await interaction.followup.send(
            "❌ Gagal memperbarui panel Live Monitor. Pastikan bot memiliki izin `View Channel`, `Send Messages`, dan `Embed Links` di channel log.",
            ephemeral=True,
        )


@voicelog_group.command(name="active", description="🟢 Lihat siapa yang sedang naik di voice terpantau & durasinya saat ini")
async def voicelog_active(interaction: discord.Interaction):
    if not interaction.guild or not _is_strict_admin(interaction.user):
        await interaction.response.send_message("❌ Khusus **Admin / Pemilik Server**.", ephemeral=True)
        return
    now = time.time()
    active_rows = [
        (vcid, uid, joined_at)
        for (gid, vcid, uid), joined_at in bot.voice_logger.active_sessions.items()
        if gid == interaction.guild.id
    ]
    if not active_rows:
        await interaction.response.send_message(
            "⚪ Belum ada member yang sedang naik di voice channel terpantau saat ini.",
            ephemeral=True,
        )
        return

    lines = []
    for vcid, uid, joined_at in sorted(active_rows, key=lambda x: x[2]):
        dur = max(0, int(now - joined_at))
        join_ts = int(joined_at)
        lines.append(
            f"• <@{uid}> di <#{vcid}> — ⏱️ **{format_voice_duration(dur)}** (`{format_hms(dur)}`) *(naik <t:{join_ts}:R>)*"
        )
    embed = styled_embed(
        title="🟢 Sesi Voice Berjalan Saat Ini",
        description="\n".join(lines[:25]),
        color=Theme.SUCCESS,
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


@voicelog_group.command(name="stats", description="🏆 Rekap total durasi member di voice channel tertentu (Khusus Admin)")
@app_commands.describe(
    voice="Filter untuk voice channel tertentu (opsional)",
    limit="Jumlah member yang ditampilkan (default: 10)",
)
async def voicelog_stats(
    interaction: discord.Interaction,
    voice: Optional[Union[discord.VoiceChannel, discord.StageChannel]] = None,
    limit: Optional[int] = 10,
):
    if not interaction.guild or not _is_strict_admin(interaction.user):
        await interaction.response.send_message("❌ Khusus **Admin / Pemilik Server**.", ephemeral=True)
        return
    limit = max(1, min(25, limit or 10))
    rows = await database.get_voice_channel_leaderboard(
        interaction.guild.id,
        voice_channel_id=voice.id if voice else None,
        limit=limit,
    )
    if not rows:
        scope = f"di {voice.mention}" if voice else "di server ini"
        await interaction.response.send_message(
            f"⚪ Belum ada riwayat durasi voice yang tercatat {scope}.",
            ephemeral=True,
        )
        return

    lines = []
    for idx, (uid, total_sec, sessions) in enumerate(rows, start=1):
        medal = "🥇" if idx == 1 else ("🥈" if idx == 2 else ("🥉" if idx == 3 else f"`#{idx}`"))
        lines.append(
            f"{medal} <@{uid}> — **{format_voice_duration(int(total_sec))}** (`{format_hms(int(total_sec))}`) · `{sessions} sesi`"
        )
    title_scope = voice.name if voice else "Semua Voice Terpantau"
    embed = styled_embed(
        title=f"🏆 Rekap Durasi Voice — {title_scope}",
        description="\n".join(lines),
        color=Theme.INFO,
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


@voicelog_group.command(name="history", description="📜 Riwayat sesi naik/turun voice terbaru (Khusus Admin)")
@app_commands.describe(
    member="Filter berdasarkan member tertentu (opsional)",
    voice="Filter berdasarkan voice channel tertentu (opsional)",
)
async def voicelog_history(
    interaction: discord.Interaction,
    member: Optional[discord.Member] = None,
    voice: Optional[Union[discord.VoiceChannel, discord.StageChannel]] = None,
):
    if not interaction.guild or not _is_strict_admin(interaction.user):
        await interaction.response.send_message("❌ Khusus **Admin / Pemilik Server**.", ephemeral=True)
        return
    rows = await database.get_voice_session_history(
        interaction.guild.id,
        voice_channel_id=voice.id if voice else None,
        user_id=member.id if member else None,
        limit=12,
    )
    if not rows:
        await interaction.response.send_message("⚪ Belum ada riwayat sesi voice yang cocok.", ephemeral=True)
        return

    lines = []
    for r in rows:
        j_ts = int(r["joined_at"])
        l_ts = int(r["left_at"])
        lines.append(
            f"• <@{r['user_id']}> di <#{r['voice_channel_id']}> — **{format_voice_duration(r['duration_seconds'])}** "
            f"(<t:{j_ts}:t> → <t:{l_ts}:t>, <t:{l_ts}:R>)"
        )
    embed = styled_embed(
        title="📜 Riwayat Sesi Voice Terbaru (Admin)",
        description="\n".join(lines),
        color=Theme.INFO,
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


@voicelog_group.command(name="off", description="⏹️ Matikan pencatatan log durasi voice di server ini")
async def voicelog_off(interaction: discord.Interaction):
    if not interaction.guild or not _is_strict_admin(interaction.user):
        await interaction.response.send_message("❌ Khusus **Admin / Pemilik Server**.", ephemeral=True)
        return
    disabled = await bot.voice_logger.disable_config(interaction.guild.id)
    if disabled:
        embed = styled_embed(
            title="⏹️ Log Durasi Voice Dimatikan",
            description="Bot tidak lagi mencatat aktivitas naik/turun voice channel di server ini.",
            color=Theme.IDLE,
        )
    else:
        embed = styled_embed(
            title="ℹ️ Sudah Nonaktif",
            description="Fitur log durasi voice memang belum aktif di server ini.",
            color=Theme.INFO,
        )
    await interaction.response.send_message(embed=embed, ephemeral=True)


bot.tree.add_command(voicelog_group)


@bot.tree.command(name="help", description="📖 Panduan lengkap perintah dan fitur bot")
async def cmd_help(interaction: discord.Interaction):
    embed = discord.Embed(
        title="",
        description=(
            f"### 📖 Panduan Bot Musik & Companion\n"
            f"{Theme.SEPARATOR}\n"
            f"Daftar lengkap fitur & perintah yang tersedia:"
        ),
        color=Theme.PLAYING,
    )

    embed.add_field(
        name="🎵 Pemutar Musik & Kontrol",
        value=(
            "`/play` — Putar dari judul/URL YouTube\n"
            "`/search` — Cari & pilih lagu via dropdown\n"
            "`/shuffle` — Acak urutan antrean lagu\n"
            "`/seek` — Loncat ke menit tertentu lagu\n"
            "`/history` — Riwayat lagu yang baru diputar\n"
            "`/filter` — Efek audio DSP (Bass, 8D, Lofi, Slowed)\n"
            "`/skip` · `/pause` · `/resume` · `/stop` · `/reset`\n"
            "`/queue` · `/nowplaying` · `/volume` · `/loop` · `/clear`\n"
            "`/autoplay` · `/radio` · `/genre` (24/7)"
        ),
        inline=True,
    )

    embed.add_field(
        name="🤖 AI & Karaoke Live",
        value=(
            "`/recommend` — Rekomendasi lagu AI interaktif\n"
            "`/aiplaylist` — AI racik playlist dari mood\n"
            "`/aidj` — Shortcut AI DJ cepat\n"
            "`/mood` — Deteksi suasana & emosi lagu\n"
            "`/singalong` — Karaoke dengan synced lyrics\n"
            "`/lyrics` — Cari lirik lengkap (LRCLIB + AI)\n"
            "`/playlist save` — Simpan playlist custom\n"
            "`/playlist load` — Muat playlist custom\n"
            "`/podcast` — Cari podcast trending"
        ),
        inline=True,
    )

    embed.add_field(
        name="🌐 Voice, Utilitas & Dashboard",
        value=(
            "`/dashboard` — Web Live Dashboard & Stats\n"
            "`/join` · `/leave` — Kontrol voice bot 24/7\n"
            "`/voicestatus` — Pasang status voice channel\n"
            "`/loghapus set` — Log pesan dihapus & diedit\n"
            "`/voicelog set` — Log durasi voice (Admin)\n"
            "`/mirror add` — Mirror chat via Webhook\n"
            "`/status` — Cek ping, uptime & memori\n"
            "\n"
            "🌙 **Sleep Timer**\n"
            "`/sleep` · `/sleeptimer` · `/sleep-cancel`\n"
            "\n"
            "🍅 **Pomodoro System**\n"
            "`/pomo-start` · `/pomo-stop` · `/pomo-status`\n"
            "\n"
            "🏆 **Voice Leaderboard**\n"
            "`/voicetop` · `/voicetime`"
        ),
        inline=True,
    )

    embed.add_field(
        name="🏛️ Tombol Interaktif",
        value=(
            "**Now Playing:**\n"
            "• `⏭️ Lewati` · `⏹️ Stop` · `📜 Antrean` · `📻 AutoPlay`\n\n"
            "**Pomodoro Live Timer:**\n"
            "• `⏸️ Jeda / Lanjut` · `⏭️ Lewati Fase` · `🛑 Selesai`"
        ),
        inline=False,
    )

    embed.set_footer(
        text=f"Ketik / untuk melihat semua perintah  •  {Theme.BRAND_NAME}",
        icon_url=bot.user.display_avatar.url if bot.user else None,
    )

    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="diag", description="🛠️ Diagnostik & tes performa menyeluruh bot (Audio, DB, AI, Voice)")
async def cmd_diag(interaction: discord.Interaction):
    """Laporan diagnostik lengkap sistem bot untuk memverifikasi performa server & modul."""
    await interaction.response.defer(ephemeral=True)
    t0 = time.time()
    guild_id = interaction.guild.id
    vc = bot.get_guild_voice_client(guild_id)

    # 1. Test Gateway & Ping
    ping_ms = round(bot.latency * 1000, 1) if bot.latency else 0
    uptime_sec = int(time.time() - bot.start_time)
    h, m = divmod(uptime_sec, 3600)
    m, s = divmod(m, 60)
    uptime_str = f"{h}j {m}m {s}d"

    # 2. Test SQLite Database Latency
    db_status = "❌ Error"
    try:
        db_t0 = time.time()
        await database.add_voice_time(interaction.user.id, guild_id, 0)
        db_ms = round((time.time() - db_t0) * 1000, 1)
        db_status = f"✅ OK (`{db_ms} ms`)"
    except Exception as e:
        db_status = f"❌ Gagal (`{e}`)"

    # 3. Test FFmpeg & Audio Engine
    ffmpeg_bin = shutil.which("ffmpeg") or FFMPEG_EXECUTABLE
    ffmpeg_status = f"✅ OK (`{ffmpeg_bin}`)" if shutil.which("ffmpeg") or FFMPEG_EXECUTABLE != "ffmpeg" else "⚠️ FFmpeg Not in PATH"
    ytdlp_which = shutil.which("yt-dlp")
    ytdlp_status = f"✅ OK (`{ytdlp_which or 'python module'}`)"

    # 4. Test Gemini AI connectivity
    ai_status = "⚪ Tidak Dikonfigurasi"
    if os.getenv("GEMINI_API_KEY"):
        try:
            ai_t0 = time.time()
            ai_res = await generate_ai_playlist("lofi chill study", track_count=3)
            ai_ms = round((time.time() - ai_t0) * 1000, 1)
            ai_status = f"✅ Aktif & Terhubung (`{ai_ms} ms`)" if ai_res else "⚠️ Tidak ada respon"
        except Exception as e:
            ai_status = f"❌ Error (`{e}`)"

    # 5. Voice & Playback Status
    v_status = "⚪ Standby (Tidak di voice channel)"
    if vc and vc.is_connected() and vc.channel:
        playing_str = "Memutar Musik 🎵" if vc.is_playing() else ("Dijeda ⏸️" if vc.is_paused() else "Standby 24/7 💤")
        v_status = f"🔊 Terhubung di **{vc.channel.name}** ({playing_str})"

    embed = discord.Embed(
        title="🛠️ Laporan Diagnostik Sistem & Bot",
        color=Theme.INFO,
        timestamp=datetime.now(timezone.utc),
    )
    embed.add_field(
        name="📡 Koneksi & Gateway Discord",
        value=f"• Latensi Gateway: `{ping_ms} ms`\n• Bot Uptime: `{uptime_str}`\n• Server Aktif: `{len(bot.guilds)} server`",
        inline=False,
    )
    embed.add_field(
        name="📦 Database & Audio Backend",
        value=f"• SQLite Database: {db_status}\n• FFmpeg Audio: {ffmpeg_status}\n• yt-dlp Extractor: {ytdlp_status}",
        inline=False,
    )
    embed.add_field(
        name="🤖 AI & Web Dashboard",
        value=f"• Google Gemini AI: {ai_status}\n• Web Server Port: `{os.getenv('PORT', 8080)}`",
        inline=False,
    )
    embed.add_field(
        name="🎙️ Status Voice Server Ini",
        value=f"• Status Voice: {v_status}",
        inline=False,
    )
    embed.set_footer(text=f"Total waktu diagnostik: {round((time.time() - t0)*1000, 1)} ms  •  {Theme.BRAND_NAME}")
    await interaction.followup.send(embed=embed, ephemeral=True)


# ─── Main Execution with Auto Restart ────────────────────────────────
if __name__ == "__main__":
    MAX_RETRIES = 5
    retry_count = 0

    while retry_count < MAX_RETRIES:
        try:
            logger.info(f"🚀 Menjalankan Bot Musik & Voice Companion... (Percobaan {retry_count + 1}/{MAX_RETRIES})")
            bot.run(TOKEN, log_handler=None, reconnect=True)
        except Exception as e:
            retry_count += 1
            logger.error(f"💥 Bot error: {e}")
            if retry_count < MAX_RETRIES:
                wait_time = min(30, 5 * retry_count)
                logger.info(f"🔄 Restarting dalam {wait_time} detik...")
                import time
                time.sleep(wait_time)
                bot = RythmVoiceBot()
            else:
                logger.critical("❌ Batas percobaan restart tercapai.")
                break
        else:
            logger.info("👋 Bot berhenti normal.")
            break
