"""
VideoDownloader Cog for Red Discord Bot

Downloads videos from YouTube, Instagram, X/Twitter, TikTok, and many other platforms
using yt-dlp and uploads them directly to Discord.
"""

import asyncio
import os
import re
import tempfile
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import discord
from redbot.core import commands, Config
from redbot.core.bot import Red
from redbot.core.data_manager import cog_data_path

try:
    import yt_dlp

    YT_DLP_AVAILABLE = True
except ImportError:
    YT_DLP_AVAILABLE = False

# Common video platform domains that yt-dlp supports
SUPPORTED_DOMAINS = [
    # YouTube
    "youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
    # Instagram
    "instagram.com",
    "instagr.am",
    # Twitter/X
    "twitter.com",
    "x.com",
    "t.co",
    # TikTok
    "tiktok.com",
    "vm.tiktok.com",
    # Reddit
    "reddit.com",
    "redd.it",
    "v.redd.it",
    # Facebook
    "facebook.com",
    "fb.watch",
    "fb.com",
    # Twitch
    "twitch.tv",
    "clips.twitch.tv",
    # Vimeo
    "vimeo.com",
    # Dailymotion
    "dailymotion.com",
    "dai.ly",
    # Streamable
    "streamable.com",
    # Imgur
    "imgur.com",
    "i.imgur.com",
    # Gfycat
    "gfycat.com",
    # Tumblr
    "tumblr.com",
    # Pinterest
    "pinterest.com",
    "pin.it",
    # Snapchat
    "snapchat.com",
    "story.snapchat.com",
    # LinkedIn
    "linkedin.com",
    # Bilibili
    "bilibili.com",
    "b23.tv",
    # Soundcloud (for audio)
    "soundcloud.com",
    # Bandcamp
    "bandcamp.com",
    # Mixcloud
    "mixcloud.com",
    # Ted
    "ted.com",
    # Coub
    "coub.com",
    # 9gag
    "9gag.com",
    # VK
    "vk.com",
    # OK.ru
    "ok.ru",
    # Rumble
    "rumble.com",
    # BitChute
    "bitchute.com",
    # Kick
    "kick.com",
    # Medal.tv
    "medal.tv",
    # Threads
    "threads.net",
    # Bluesky
    "bsky.app",
]

URL_PATTERN = re.compile(r'https?://[^\s<>"{}|\\^`\[\]]+', re.IGNORECASE)


class VideoDownloader(commands.Cog):
    """Download and upload videos from various platforms to Discord."""

    __version__ = "1.3.1"
    __author__ = "red-yt-dlp contributors"

    # Discord file size limits (in bytes)
    DISCORD_FILE_LIMIT = 20 * 1024 * 1024  # 20 MiB for regular/level 1 servers
    DISCORD_TIER_2_LIMIT = 50 * 1024 * 1024  # 50 MiB for level 2 boosted servers
    DISCORD_TIER_3_LIMIT = 100 * 1024 * 1024  # 100 MB for level 3 boosted servers

    # yt-dlp codec names vary by extractor. These patterns intentionally make
    # codec compatibility take precedence over yt-dlp's normal quality sorting.
    CODEC_PREFERENCES = (
        r"(?i)^(?:hevc|h265|x265|hev1|hvc1)",
        r"(?i)^(?:h264|x264|avc1?)",
        r"(?i)^vp0?9",
    )
    MAX_FORMAT_ATTEMPTS = 10
    VIDEO_EXTENSIONS = frozenset({".avi", ".flv", ".mkv", ".mov", ".mp4", ".webm"})

    def __init__(self, bot: Red):
        self.bot = bot
        self.config = Config.get_conf(
            self, identifier=8675309867530986753, force_registration=True
        )
        default_guild = {
            "max_duration": 600,  # 10 minutes max by default
            "max_filesize": 20,  # 20 MB by default (in MB)
            "allowed_channels": [],  # Empty = all channels allowed
            "cooldown": 30,  # Seconds between uses per user
            "delete_command": False,  # Delete the command message after successful upload
            "auto_download_channels": [],  # Channels where links are auto-downloaded
        }
        self.config.register_guild(**default_guild)
        self._cooldowns: dict[
            int, dict[int, float]
        ] = {}  # guild_id -> {user_id -> timestamp}

        # Cookie directory in cog data directory
        self._cookies_dir = cog_data_path(self) / "cookies"

        # Platform to cookie file mapping
        # Maps domain patterns to platform names for cookie file selection
        self._platform_domains = {
            "instagram": ["instagram.com", "instagr.am"],
            "twitter": ["twitter.com", "x.com", "t.co"],
            "reddit": ["reddit.com", "redd.it", "v.redd.it"],
            "facebook": ["facebook.com", "fb.watch", "fb.com"],
            "tiktok": ["tiktok.com", "vm.tiktok.com"],
            "youtube": ["youtube.com", "youtu.be", "youtube-nocookie.com"],
            "twitch": ["twitch.tv", "clips.twitch.tv"],
            "vimeo": ["vimeo.com"],
            "bilibili": ["bilibili.com", "b23.tv"],
        }

        # Supported platform names for cookie commands
        self._supported_platforms = list(self._platform_domains.keys()) + ["default"]

    def _get_upload_limit(self, guild: discord.Guild, configured_mb: int) -> int:
        """Return the lower of the configured and Discord upload limits."""
        configured_limit = max(1, configured_mb) * 1024 * 1024

        if guild.premium_tier >= 3:
            tier_limit = self.DISCORD_TIER_3_LIMIT
        elif guild.premium_tier >= 2:
            tier_limit = self.DISCORD_TIER_2_LIMIT
        else:
            tier_limit = self.DISCORD_FILE_LIMIT

        # discord.py derives this property from its own table, not a live API
        # value. Older releases can still report 10 MiB for unboosted guilds.
        # Use the current tier allowance as a floor while accepting increases
        # exposed by newer library releases.
        reported_limit = getattr(guild, "filesize_limit", None)
        if isinstance(reported_limit, int) and reported_limit > 0:
            tier_limit = max(tier_limit, reported_limit)
        return min(configured_limit, tier_limit)

    @staticmethod
    async def _report_status_error(
        status_msg: discord.Message,
        channel,
        content: str,
    ) -> None:
        """Edit a status message, falling back to a new message if it is gone."""
        try:
            await status_msg.edit(content=content)
        except discord.NotFound:
            try:
                await channel.send(content)
            except discord.HTTPException:
                pass
        except discord.HTTPException:
            pass

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """Listen for messages in auto-download channels."""
        # Ignore DMs, bots, and if yt-dlp isn't available
        if not message.guild or message.author.bot or not YT_DLP_AVAILABLE:
            return

        if await self.bot.cog_disabled_in_guild(self, message.guild):
            return

        # Check if this channel is an auto-download channel
        auto_channels = await self.config.guild(message.guild).auto_download_channels()
        if message.channel.id not in auto_channels:
            return

        # Extract supported URLs from the message
        urls = self._extract_supported_urls(message.content)
        if not urls:
            return

        # Get guild config
        guild_config = await self.config.guild(message.guild).all()
        max_duration = guild_config["max_duration"]
        max_filesize = guild_config["max_filesize"]
        actual_limit = self._get_upload_limit(message.guild, max_filesize)

        # Track if we successfully uploaded at least one video
        any_successful = False

        # Process each URL (limit to first 3 to prevent spam)
        for url in urls[:3]:
            # Send initial status
            status_msg = await message.channel.send(
                "🔍 Auto-downloading video from link..."
            )

            try:
                # Get video info
                info = await self._get_video_info(url)

                if not info:
                    await status_msg.edit(
                        content="❌ Could not fetch video info for this link."
                    )
                    continue

                # Check duration
                duration = info.get("duration", 0) or 0
                if duration > max_duration:
                    await status_msg.edit(
                        content=f"❌ Video too long ({duration // 60}:{duration % 60:02d} > {max_duration // 60} min limit)"
                    )
                    continue

                title = info.get("title", "video")[:100]

                await status_msg.edit(content=f"⬇️ Downloading: **{title}**...")

                # Download
                with tempfile.TemporaryDirectory() as temp_dir:
                    output_template = os.path.join(temp_dir, "video.%(ext)s")
                    success, error = await self._download_video(
                        url, output_template, actual_limit
                    )

                    if not success:
                        await status_msg.edit(
                            content=f"❌ Download failed: {error[:100]}"
                        )
                        continue

                    # Find the completed output, ignoring leftover stream fragments.
                    video_file = self._get_downloaded_video(Path(temp_dir))
                    if video_file is None:
                        await status_msg.edit(content="❌ No video file found.")
                        continue

                    file_size = video_file.stat().st_size

                    # Check the final post-processed file size. Separate video and
                    # audio streams can each fit while their merged file does not.
                    if file_size > actual_limit:
                        await status_msg.edit(
                            content=f"❌ File too large ({file_size / (1024 * 1024):.1f} MB > {actual_limit / (1024 * 1024):.0f} MB)"
                        )
                        continue

                    await status_msg.edit(content="📤 Uploading...")

                    embed = discord.Embed(title=title, url=url)

                    # Upload
                    discord_file = discord.File(
                        video_file, filename=f"{title[:50].replace(' ', '_')}.mp4"
                    )

                    await message.channel.send(embed=embed, file=discord_file)
                    try:
                        await status_msg.delete()
                    except discord.HTTPException:
                        pass
                    any_successful = True

            except Exception as e:
                if isinstance(e, discord.HTTPException) and e.status == 413:
                    error_message = (
                        "❌ Discord rejected the upload as too large. "
                        f"The current limit is {actual_limit / (1024 * 1024):.0f} MB."
                    )
                else:
                    error_message = f"❌ Error: {str(e)[:100]}"
                await self._report_status_error(
                    status_msg, message.channel, error_message
                )

        # Delete original message after all URLs processed if at least one was successful
        if any_successful:
            try:
                await message.delete()
            except discord.HTTPException:
                pass

    def format_help_for_context(self, ctx: commands.Context) -> str:
        """Show version in help."""
        pre_processed = super().format_help_for_context(ctx)
        return f"{pre_processed}\n\nCog Version: {self.__version__}"

    async def red_delete_data_for_user(self, **kwargs):
        """Remove transient cooldown entries associated with a Discord user."""
        user_id = kwargs.get("user_id")
        if user_id is None:
            return

        for guild_cooldowns in self._cooldowns.values():
            guild_cooldowns.pop(user_id, None)

    @staticmethod
    def _hostname_matches(hostname: str, domain: str) -> bool:
        """Return whether a hostname is a domain or one of its subdomains."""
        hostname = hostname.lower().rstrip(".")
        domain = domain.lower().rstrip(".")
        return hostname == domain or hostname.endswith(f".{domain}")

    @staticmethod
    def _get_hostname(url: str) -> Optional[str]:
        """Extract a normalized HTTP(S) hostname from a URL."""
        try:
            parsed = urlparse(url)
        except ValueError:
            return None

        if parsed.scheme.lower() not in {"http", "https"}:
            return None
        return parsed.hostname.lower().rstrip(".") if parsed.hostname else None

    def _get_cookies_path(self, url: Optional[str] = None) -> Optional[Path]:
        """Get the path to cookies file for a given URL.

        Checks for platform-specific cookies first, then falls back to default.
        """
        if url:
            platform = self._get_platform_from_url(url)
            if platform:
                platform_cookie = self._cookies_dir / f"{platform}.txt"
                if platform_cookie.exists():
                    return platform_cookie

        # Fall back to default cookies
        default_cookie = self._cookies_dir / "default.txt"
        if default_cookie.exists():
            return default_cookie

        # Legacy support: check old single cookie file location
        legacy_path = self._cookies_dir.parent / "cookies.txt"
        if legacy_path.exists():
            return legacy_path

        return None

    def _get_platform_from_url(self, url: str) -> Optional[str]:
        """Determine the platform name from a URL."""
        hostname = self._get_hostname(url)
        if not hostname:
            return None

        for platform, domains in self._platform_domains.items():
            if any(self._hostname_matches(hostname, domain) for domain in domains):
                return platform
        return None

    def _get_all_cookie_files(self) -> dict[str, Path]:
        """Get all configured cookie files."""
        cookies = {}

        if not self._cookies_dir.exists():
            # Check for legacy cookie file
            legacy_path = self._cookies_dir.parent / "cookies.txt"
            if legacy_path.exists():
                cookies["default (legacy)"] = legacy_path
            return cookies

        for cookie_file in self._cookies_dir.glob("*.txt"):
            platform_name = cookie_file.stem
            cookies[platform_name] = cookie_file

        return cookies

    def _extract_supported_urls(self, text: str) -> list[str]:
        """Extract URLs from text that match supported video platforms."""
        urls = URL_PATTERN.findall(text)
        supported_urls = []

        for url in urls:
            # Clean up URL (remove trailing punctuation)
            url = url.rstrip(".,;:!?)'\"")
            hostname = self._get_hostname(url)
            if hostname and any(
                self._hostname_matches(hostname, domain) for domain in SUPPORTED_DOMAINS
            ):
                supported_urls.append(url)

        return supported_urls

    def _check_cooldown(
        self, guild_id: int, user_id: int, cooldown: int
    ) -> Optional[int]:
        """Check if user is on cooldown. Returns remaining seconds or None."""
        import time

        if guild_id not in self._cooldowns:
            self._cooldowns[guild_id] = {}

        current_time = time.time()
        last_use = self._cooldowns[guild_id].get(user_id, 0)

        if current_time - last_use < cooldown:
            return int(cooldown - (current_time - last_use))

        self._cooldowns[guild_id][user_id] = current_time
        return None

    def _get_format_selector(
        self,
        max_filesize: int,
        url: Optional[str] = None,
        excluded_format_ids: Optional[set[str]] = None,
    ) -> str:
        """Build a codec-prioritized yt-dlp format selector."""
        size_filters = f"[filesize<?{max_filesize}][filesize_approx<?{max_filesize}]"

        def escape_filter_value(value: str) -> str:
            return value.replace("\\", "\\\\").replace("'", "\\'")

        exclusion_filters = "".join(
            f"[format_id!='{escape_filter_value(format_id)}']"
            for format_id in sorted(excluded_format_ids or set())
        )
        video_filters = f"{size_filters}{exclusion_filters}"

        platform = self._get_platform_from_url(url or "")
        selectors = []
        if platform == "youtube":
            # bv* can keep a bundled dub and discard the selected English audio.
            # Try video-only + English or an English progressive file first.
            english = "[language~='(?i)^en(?:[-_]|$)']"
            codec_filters = [f"[vcodec~='{p}']" for p in self.CODEC_PREFERENCES]
            for codec in [*codec_filters, ""]:
                video = f"{codec}{video_filters}"
                selectors.append(f"(bv{video}+ba{english}/b{video}{english})")

        # Keep the usual selection when no English track is available or labeled.
        for index, codec_pattern in enumerate(self.CODEC_PREFERENCES):
            selectors.append(
                f"(bv*[vcodec~='{codec_pattern}']{video_filters}"
                f"+ba/b[vcodec~='{codec_pattern}']{video_filters})"
            )

            # Instagram's progressive H.264/AAC MP4 copies are sometimes
            # reported with unknown codec metadata. Try the best progressive
            # MP4 after known H.264 and before known VP9 so these compatible
            # copies are not skipped in favor of a VP9 DASH stream.
            if index == 1 and platform == "instagram":
                selectors.append(f"b[ext=mp4]{video_filters}")

        # Unknown file sizes pass the `?` filters and are checked after download.
        selectors.append(f"(bv*{video_filters}+ba/b{video_filters})")
        return "/".join(selectors)

    def _get_ydl_opts(
        self,
        output_path: str,
        max_filesize: int,
        url: Optional[str] = None,
        excluded_format_ids: Optional[set[str]] = None,
    ) -> dict:
        """Get yt-dlp options for downloading."""
        opts = {
            # Prefer HEVC/H.265, then H.264, then VP9. Within each codec,
            # yt-dlp still chooses the best available quality.
            "format": self._get_format_selector(max_filesize, url, excluded_format_ids),
            "outtmpl": output_path,
            "quiet": True,
            "no_warnings": True,
            "extract_flat": False,
            "noplaylist": True,
            "max_filesize": max_filesize,
            "merge_output_format": "mp4",
            # FFmpeg post-processing for merging and converting
            "postprocessors": [
                {
                    "key": "FFmpegVideoConvertor",
                    "preferedformat": "mp4",
                }
            ],
            # Cookies and headers for better compatibility
            "http_headers": {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            },
            # Handle age-restricted content
            "age_limit": 18,
            # Socket timeout
            "socket_timeout": 30,
            # Retries
            "retries": 3,
            # Allow merging of separate video/audio streams (needed for Reddit, etc.)
            "format_sort": ["res", "ext:mp4:m4a", f"size:{max_filesize}"],
        }

        # Add cookies if available (platform-specific or default)
        cookies_path = self._get_cookies_path(url)
        if cookies_path:
            opts["cookiefile"] = str(cookies_path)

        return opts

    def _get_info_opts(self, url: Optional[str] = None) -> dict:
        """Get yt-dlp options for extracting info."""
        opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": False,
            "noplaylist": True,
        }

        # Add cookies if available (platform-specific or default)
        cookies_path = self._get_cookies_path(url)
        if cookies_path:
            opts["cookiefile"] = str(cookies_path)

        return opts

    async def _get_video_info(self, url: str) -> Optional[dict]:
        """Extract video information without downloading."""
        ydl_opts = self._get_info_opts(url)

        def extract():
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                return ydl.extract_info(url, download=False)

        try:
            loop = asyncio.get_event_loop()
            return await loop.run_in_executor(None, extract)
        except Exception:
            return None

    def _get_downloaded_video(self, output_dir: Path) -> Optional[Path]:
        """Return the completed video output, excluding stream fragments."""
        candidates = [
            path
            for path in output_dir.glob("video.*")
            if path.is_file()
            and path.stem == "video"
            and path.suffix.lower() in self.VIDEO_EXTENSIONS
        ]
        return max(candidates, key=lambda path: path.stat().st_size, default=None)

    async def _download_video(
        self, url: str, output_path: str, max_filesize: int
    ) -> tuple[bool, str]:
        """Download the best format that fits, retrying lower-quality formats."""
        output_dir = Path(output_path).parent
        excluded_format_ids: set[str] = set()
        oversized_size = 0

        for _attempt in range(self.MAX_FORMAT_ATTEMPTS):
            ydl_opts = self._get_ydl_opts(
                output_path, max_filesize, url, excluded_format_ids
            )

            def download():
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    return ydl.extract_info(url, download=True)

            try:
                loop = asyncio.get_event_loop()
                info = await loop.run_in_executor(None, download)
            except yt_dlp.utils.DownloadError as e:
                error_msg = str(e)
                if "login" in error_msg.lower() or "cookie" in error_msg.lower():
                    return (False, "login_required")
                return (False, error_msg[:200])
            except Exception as e:
                return (False, str(e)[:200])

            selected_downloads = info.get("requested_downloads") or []
            if not selected_downloads:
                selected_downloads = [info]

            # Merged IDs (e.g. 137+140) never match individual format filters.
            # Retry with a different video stream while keeping audio eligible.
            selected_downloads = [
                stream
                for download_info in selected_downloads
                for stream in download_info.get("requested_formats") or [download_info]
                if stream.get("vcodec") != "none"
            ]
            selected_ids = {
                str(download_info["format_id"])
                for download_info in selected_downloads
                if download_info.get("format_id") is not None
            }
            selected_urls = {
                download_info["url"]
                for download_info in selected_downloads
                if download_info.get("url")
            }

            # Some extractors expose the same media URL under multiple format
            # IDs. Exclude all aliases so a retry cannot download the same
            # oversized file again under a different ID.
            selected_ids.update(
                str(format_info["format_id"])
                for format_info in info.get("formats") or []
                if format_info.get("format_id") is not None
                and format_info.get("url") in selected_urls
            )

            video_file = self._get_downloaded_video(output_dir)
            if video_file is not None:
                file_size = video_file.stat().st_size
                if file_size <= max_filesize:
                    return (True, "")
                oversized_size = file_size

            new_ids = selected_ids - excluded_format_ids
            if not new_ids:
                break
            excluded_format_ids.update(new_ids)

            try:
                for path in output_dir.glob("video.*"):
                    if path.is_file():
                        path.unlink()
            except OSError as e:
                return (False, f"Could not prepare a lower-quality retry: {e}")

        limit_mb = max_filesize / (1024 * 1024)
        if not oversized_size:
            return (
                False,
                f"No available quality fits the {limit_mb:.0f} MB upload limit.",
            )

        size_mb = oversized_size / (1024 * 1024)
        return (
            False,
            f"No available quality fits the upload limit "
            f"({size_mb:.1f} MB > {limit_mb:.0f} MB).",
        )

    @commands.guild_only()
    @commands.command(name="download", aliases=["dl", "vid", "video"])
    async def download_video(self, ctx: commands.Context, url: str):
        """
        Download a video from a URL and upload it to Discord.

        Supports YouTube, Instagram, X/Twitter, TikTok, Reddit, and many more platforms.

        **Examples:**
        `[p]download https://www.youtube.com/watch?v=dQw4w9WgXcQ`
        `[p]download https://twitter.com/user/status/123456789`
        `[p]download https://www.instagram.com/reel/ABC123/`

        **Aliases:** `[p]dl`, `[p]vid`, `[p]video`
        """
        if not YT_DLP_AVAILABLE:
            return await ctx.send(
                "❌ `yt-dlp` is not installed. Please ask the bot owner to install it with:\n"
                '```\npython -m pip install -U "yt-dlp[default,curl-cffi]"\n```'
            )

        # Check if channel is allowed
        guild_config = await self.config.guild(ctx.guild).all()
        allowed_channels = guild_config["allowed_channels"]

        if allowed_channels and ctx.channel.id not in allowed_channels:
            return await ctx.send("❌ Video downloads are not allowed in this channel.")

        # Check cooldown (bypass for admins/mods)
        if not await self.bot.is_mod(ctx.author):
            remaining = self._check_cooldown(
                ctx.guild.id, ctx.author.id, guild_config["cooldown"]
            )
            if remaining:
                return await ctx.send(
                    f"⏳ Please wait **{remaining}** seconds before downloading another video."
                )

        max_duration = guild_config["max_duration"]
        max_filesize = guild_config["max_filesize"]
        actual_limit = self._get_upload_limit(ctx.guild, max_filesize)

        # Send initial status message
        status_msg = await ctx.send("🔍 Fetching video information...")

        try:
            # Get video info first
            info = await self._get_video_info(url)

            if not info:
                # Check if cookies might help
                cookies_exist = self._get_cookies_path() is not None
                error_msg = "❌ Could not fetch video information. The URL may be invalid or the platform may not be supported."

                if not cookies_exist and any(
                    x in url.lower() for x in ["instagram.com", "instagram"]
                ):
                    error_msg += (
                        "\n\n💡 **Tip:** Instagram requires authentication. Ask the bot owner "
                        f"to set up cookies with `{ctx.clean_prefix}downloadset cookies`."
                    )

                return await status_msg.edit(content=error_msg)

            # Check duration
            duration = info.get("duration", 0) or 0
            if duration > max_duration:
                return await status_msg.edit(
                    content=f"❌ Video is too long! Maximum duration is **{max_duration // 60}** minutes, "
                    f"but this video is **{duration // 60}:{duration % 60:02d}**."
                )

            title = info.get("title", "video")[:100]  # Truncate long titles

            await status_msg.edit(content=f"⬇️ Downloading: **{title}**...")

            # Create temp directory for download
            with tempfile.TemporaryDirectory() as temp_dir:
                output_template = os.path.join(temp_dir, "video.%(ext)s")

                # Download the video
                success, error = await self._download_video(
                    url, output_template, actual_limit
                )

                if not success:
                    if error == "login_required":
                        cookies_exist = self._get_cookies_path() is not None
                        if cookies_exist:
                            return await status_msg.edit(
                                content="❌ Download failed. The cookies may have expired.\n"
                                f"Ask the bot owner to update cookies with "
                                f"`{ctx.clean_prefix}downloadset cookies`."
                            )
                        else:
                            return await status_msg.edit(
                                content="❌ This video requires login/authentication.\n"
                                f"Ask the bot owner to set up cookies with "
                                f"`{ctx.clean_prefix}downloadset cookies`."
                            )
                    return await status_msg.edit(
                        content=f"❌ Failed to download the video: {error}"
                    )

                # Find the completed output, ignoring leftover stream fragments.
                video_file = self._get_downloaded_video(Path(temp_dir))
                if video_file is None:
                    return await status_msg.edit(
                        content="❌ Download completed but no video file was found."
                    )

                file_size = video_file.stat().st_size

                # Check the final post-processed file size. Separate video and
                # audio streams can each fit while their merged file does not.
                if file_size > actual_limit:
                    size_mb = file_size / (1024 * 1024)
                    limit_mb = actual_limit / (1024 * 1024)
                    return await status_msg.edit(
                        content=f"❌ Video file is too large! (**{size_mb:.1f} MB** > **{limit_mb:.0f} MB** limit)\n"
                        "Try a shorter video or lower quality source."
                    )

                await status_msg.edit(content="📤 Uploading to Discord...")

                embed = discord.Embed(title=title, url=url)

                # Upload the file
                discord_file = discord.File(
                    video_file, filename=f"{title[:50].replace(' ', '_')}.mp4"
                )

                await ctx.send(embed=embed, file=discord_file)
                try:
                    await status_msg.delete()
                except discord.HTTPException:
                    pass

                # Delete the original command message if setting is enabled
                if guild_config.get("delete_command", False):
                    try:
                        await ctx.message.delete()
                    except discord.HTTPException:
                        pass  # Ignore if we can't delete (missing permissions, etc.)

        except discord.HTTPException as e:
            if e.status == 413:
                error_message = (
                    "❌ Discord rejected the upload as too large. "
                    f"The current limit is {actual_limit / (1024 * 1024):.0f} MB."
                )
            else:
                error_message = f"❌ Discord error: {e.text}"
            await self._report_status_error(status_msg, ctx.channel, error_message)
        except Exception as e:
            await self._report_status_error(
                status_msg,
                ctx.channel,
                f"❌ An unexpected error occurred: {str(e)[:200]}",
            )

    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    @commands.group(name="downloadset", aliases=["dlset"])
    async def download_settings(self, ctx: commands.Context):
        """Configure video download settings for this server."""
        if ctx.invoked_subcommand is None:
            guild_config = await self.config.guild(ctx.guild).all()
            cookie_files = self._get_all_cookie_files()

            embed = discord.Embed(
                title="Video Downloader Settings", color=discord.Color.blue()
            )
            embed.add_field(
                name="Max Duration",
                value=f"{guild_config['max_duration'] // 60} minutes",
                inline=True,
            )
            embed.add_field(
                name="Max File Size",
                value=f"{guild_config['max_filesize']} MB",
                inline=True,
            )
            actual_limit = self._get_upload_limit(
                ctx.guild, guild_config["max_filesize"]
            )
            embed.add_field(
                name="Effective Upload Limit",
                value=f"{actual_limit / (1024 * 1024):.0f} MB",
                inline=True,
            )
            embed.add_field(
                name="Cooldown",
                value=f"{guild_config['cooldown']} seconds",
                inline=True,
            )

            # Show cookie status
            if cookie_files:
                cookie_list = ", ".join(
                    f"`{name}`" for name in sorted(cookie_files.keys())
                )
                embed.add_field(name="🍪 Cookies", value=cookie_list, inline=True)
            else:
                embed.add_field(
                    name="🍪 Cookies", value="❌ None configured", inline=True
                )

            embed.add_field(
                name="Delete Command",
                value="✅ Enabled" if guild_config["delete_command"] else "❌ Disabled",
                inline=True,
            )

            if guild_config["allowed_channels"]:
                channels = [f"<#{ch}>" for ch in guild_config["allowed_channels"]]
                embed.add_field(
                    name="Allowed Channels",
                    value=", ".join(channels) or "All channels",
                    inline=False,
                )
            else:
                embed.add_field(
                    name="Allowed Channels", value="All channels", inline=False
                )

            if guild_config["auto_download_channels"]:
                auto_channels = [
                    f"<#{ch}>" for ch in guild_config["auto_download_channels"]
                ]
                embed.add_field(
                    name="🤖 Auto-Download Channels",
                    value=", ".join(auto_channels),
                    inline=False,
                )
            else:
                embed.add_field(
                    name="🤖 Auto-Download Channels",
                    value="None configured",
                    inline=False,
                )

            await ctx.send(embed=embed)

    @download_settings.command(name="maxduration", aliases=["duration"])
    async def set_max_duration(self, ctx: commands.Context, minutes: int):
        """
        Set the maximum video duration in minutes.

        **Example:** `[p]downloadset maxduration 5` (5 minutes max)
        """
        if minutes < 1 or minutes > 60:
            return await ctx.send("❌ Duration must be between 1 and 60 minutes.")

        await self.config.guild(ctx.guild).max_duration.set(minutes * 60)
        await ctx.send(f"✅ Maximum video duration set to **{minutes}** minutes.")

    @download_settings.command(name="maxsize", aliases=["size", "filesize"])
    async def set_max_filesize(self, ctx: commands.Context, megabytes: int):
        """
        Set the maximum file size in MB.

        Discord's upload limit also applies. Use `[p]downloadset` to see the
        effective upload limit for this server.

        **Example:** `[p]downloadset maxsize 20` (20 MB max)
        """
        if megabytes < 1 or megabytes > 500:
            return await ctx.send("❌ File size must be between 1 and 500 MB.")

        await self.config.guild(ctx.guild).max_filesize.set(megabytes)
        actual_limit = self._get_upload_limit(ctx.guild, megabytes)
        await ctx.send(
            f"✅ Maximum file size set to **{megabytes}** MB.\n"
            f"Effective upload limit: **{actual_limit / (1024 * 1024):.0f}** MB."
        )

    @download_settings.command(name="cooldown", aliases=["cd"])
    async def set_cooldown(self, ctx: commands.Context, seconds: int):
        """
        Set the cooldown between downloads per user in seconds.

        **Example:** `[p]downloadset cooldown 60` (60 seconds between downloads)
        """
        if seconds < 0 or seconds > 3600:
            return await ctx.send("❌ Cooldown must be between 0 and 3600 seconds.")

        await self.config.guild(ctx.guild).cooldown.set(seconds)
        await ctx.send(f"✅ Download cooldown set to **{seconds}** seconds.")

    @download_settings.command(name="deletecommand", aliases=["delcmd", "deletecmd"])
    async def set_delete_command(self, ctx: commands.Context, enabled: bool):
        """
        Toggle whether to delete the command message after successful upload.

        **Examples:**
        `[p]downloadset deletecommand true` - Delete command messages
        `[p]downloadset deletecommand false` - Keep command messages

        **Note:** The bot needs "Manage Messages" permission for this to work.
        """
        await self.config.guild(ctx.guild).delete_command.set(enabled)

        if enabled:
            # Check if bot has permission
            if not ctx.channel.permissions_for(ctx.guild.me).manage_messages:
                await ctx.send(
                    "✅ Delete command **enabled**, but ⚠️ I don't have the **Manage Messages** "
                    "permission in this channel. Please grant it for this feature to work."
                )
            else:
                await ctx.send(
                    "✅ Command messages will be **deleted** after successful uploads."
                )
        else:
            await ctx.send("✅ Command messages will be **kept** after uploads.")

    @download_settings.command(name="addchannel", aliases=["allowchannel"])
    async def add_allowed_channel(
        self, ctx: commands.Context, channel: discord.TextChannel
    ):
        """
        Add a channel where video downloads are allowed.

        If no channels are set, downloads are allowed everywhere.

        **Example:** `[p]downloadset addchannel #videos`
        """
        async with self.config.guild(ctx.guild).allowed_channels() as channels:
            if channel.id not in channels:
                channels.append(channel.id)
                await ctx.send(f"✅ {channel.mention} added to allowed channels.")
            else:
                await ctx.send(f"❌ {channel.mention} is already in the allowed list.")

    @download_settings.command(name="removechannel", aliases=["delchannel"])
    async def remove_allowed_channel(
        self, ctx: commands.Context, channel: discord.TextChannel
    ):
        """
        Remove a channel from the allowed list.

        **Example:** `[p]downloadset removechannel #videos`
        """
        async with self.config.guild(ctx.guild).allowed_channels() as channels:
            if channel.id in channels:
                channels.remove(channel.id)
                await ctx.send(f"✅ {channel.mention} removed from allowed channels.")
            else:
                await ctx.send(f"❌ {channel.mention} is not in the allowed list.")

    @download_settings.command(name="clearchannels", aliases=["resetchangels"])
    async def clear_allowed_channels(self, ctx: commands.Context):
        """
        Clear all channel restrictions (allow downloads everywhere).
        """
        await self.config.guild(ctx.guild).allowed_channels.set([])
        await ctx.send(
            "✅ Channel restrictions cleared. Downloads are now allowed in all channels."
        )

    @download_settings.command(name="autochannel", aliases=["auto"])
    async def add_auto_channel(
        self, ctx: commands.Context, channel: discord.TextChannel
    ):
        """
        Add a channel where videos are automatically downloaded from links.

        In auto-download channels, users don't need to use the `[p]download` command.
        Any message containing a supported video link will be automatically processed.

        **Example:** `[p]downloadset autochannel #videos`

        **Note:** Up to 3 links per message will be processed to prevent spam.
        """
        async with self.config.guild(ctx.guild).auto_download_channels() as channels:
            if channel.id not in channels:
                channels.append(channel.id)
                await ctx.send(
                    f"✅ {channel.mention} is now an **auto-download channel**.\n"
                    f"Any supported video links posted there will be automatically downloaded."
                )
            else:
                await ctx.send(
                    f"❌ {channel.mention} is already an auto-download channel."
                )

    @download_settings.command(name="removeauto", aliases=["delauto", "rmauto"])
    async def remove_auto_channel(
        self, ctx: commands.Context, channel: discord.TextChannel
    ):
        """
        Remove a channel from auto-download.

        **Example:** `[p]downloadset removeauto #videos`
        """
        async with self.config.guild(ctx.guild).auto_download_channels() as channels:
            if channel.id in channels:
                channels.remove(channel.id)
                await ctx.send(
                    f"✅ {channel.mention} is no longer an auto-download channel."
                )
            else:
                await ctx.send(f"❌ {channel.mention} is not an auto-download channel.")

    @download_settings.command(name="clearauto", aliases=["resetauto"])
    async def clear_auto_channels(self, ctx: commands.Context):
        """
        Remove all auto-download channels.
        """
        await self.config.guild(ctx.guild).auto_download_channels.set([])
        await ctx.send("✅ All auto-download channels have been cleared.")

    @commands.is_owner()
    @download_settings.command(name="cookies")
    async def set_cookies(self, ctx: commands.Context, platform: str = None):
        """
        Set up cookies for a specific platform or as default.

        **Supported platforms:** instagram, twitter, reddit, facebook, tiktok, youtube, twitch, vimeo, bilibili, default

        **Examples:**
        `[p]downloadset cookies instagram` - Set cookies for Instagram
        `[p]downloadset cookies twitter` - Set cookies for Twitter/X
        `[p]downloadset cookies default` - Set fallback cookies for all other sites

        **How to get cookies:**
        1. Install a browser extension like "Get cookies.txt LOCALLY"
        2. Log into the platform in your browser
        3. Use the extension to export cookies as a .txt file
        4. Upload the cookies.txt file when prompted

        **Note:** This command is owner-only for security.
        """
        if platform is None:
            # Show help with available platforms
            platforms_list = ", ".join(f"`{p}`" for p in self._supported_platforms)
            embed = discord.Embed(
                title="🍪 Cookie Setup",
                description=(
                    f"Please specify a platform to set cookies for.\n\n"
                    f"**Supported platforms:**\n{platforms_list}\n\n"
                    f"**Usage:** `{ctx.clean_prefix}downloadset cookies <platform>`\n\n"
                    f"**Examples:**\n"
                    f"• `{ctx.clean_prefix}downloadset cookies instagram`\n"
                    f"• `{ctx.clean_prefix}downloadset cookies twitter`\n"
                    f"• `{ctx.clean_prefix}downloadset cookies default` (fallback for all sites)"
                ),
                color=discord.Color.blue(),
            )
            return await ctx.send(embed=embed)

        platform = platform.lower()
        if platform not in self._supported_platforms:
            platforms_list = ", ".join(f"`{p}`" for p in self._supported_platforms)
            return await ctx.send(
                f"❌ Unknown platform `{platform}`.\n\nSupported platforms: {platforms_list}"
            )

        # Platform-specific instructions
        platform_urls = {
            "instagram": "instagram.com",
            "twitter": "twitter.com or x.com",
            "reddit": "reddit.com",
            "facebook": "facebook.com",
            "tiktok": "tiktok.com",
            "youtube": "youtube.com",
            "twitch": "twitch.tv",
            "vimeo": "vimeo.com",
            "bilibili": "bilibili.com",
            "default": "any site you need",
        }

        site_url = platform_urls.get(platform, platform)

        embed = discord.Embed(
            title=f"🍪 Cookie Setup - {platform.title()}",
            description=(
                f"**How to get your cookies:**\n"
                f"1. Install a browser extension:\n"
                f"   • Chrome: [Get cookies.txt LOCALLY](https://chrome.google.com/webstore/detail/get-cookiestxt-locally/cclelndahbckbenkjhflpdbgdldlbecc)\n"
                f"   • Firefox: [cookies.txt](https://addons.mozilla.org/en-US/firefox/addon/cookies-txt/)\n"
                f"2. Log into **{site_url}** in your browser\n"
                f"3. Use the extension to export cookies\n"
                f"4. Upload the `cookies.txt` file as a reply to this message\n\n"
                f"⏳ Waiting for your `cookies.txt` file..."
            ),
            color=discord.Color.orange(),
        )
        embed.set_footer(
            text="You have 60 seconds to upload the file. Type 'cancel' to abort."
        )

        await ctx.send(embed=embed)

        def check(m):
            if m.author.id != ctx.author.id or m.channel.id != ctx.channel.id:
                return False
            if m.content.lower() == "cancel":
                return True
            if m.attachments:
                return True
            return False

        try:
            response = await self.bot.wait_for("message", timeout=60.0, check=check)

            if response.content.lower() == "cancel":
                return await ctx.send("❌ Cookie setup cancelled.")

            if not response.attachments:
                return await ctx.send(
                    "❌ No file attached. Please run the command again and upload a cookies.txt file."
                )

            attachment = response.attachments[0]

            if not attachment.filename.endswith(".txt"):
                return await ctx.send("❌ Please upload a `.txt` file.")

            # Download and save the cookies file
            cookies_content = await attachment.read()

            # Ensure the cookies directory exists
            self._cookies_dir.mkdir(parents=True, exist_ok=True)

            # Save the cookies with platform-specific name
            cookie_path = self._cookies_dir / f"{platform}.txt"
            cookie_path.write_bytes(cookies_content)

            # Try to delete the user's message with cookies for security
            try:
                await response.delete()
            except discord.HTTPException:
                pass

            await ctx.send(
                f"✅ Cookies for **{platform}** saved successfully!\n"
                f"🔒 Your message with the cookies file has been deleted for security."
            )

        except asyncio.TimeoutError:
            await ctx.send(
                "❌ Timed out waiting for cookies file. Please run the command again."
            )

    @commands.is_owner()
    @download_settings.command(
        name="clearcookies", aliases=["deletecookies", "rmcookies"]
    )
    async def clear_cookies(self, ctx: commands.Context, platform: str = None):
        """
        Delete stored cookies for a specific platform or all cookies.

        **Examples:**
        `[p]downloadset clearcookies instagram` - Delete Instagram cookies
        `[p]downloadset clearcookies all` - Delete ALL cookies

        **Note:** This command is owner-only for security.
        """
        if platform is None:
            cookie_files = self._get_all_cookie_files()
            if cookie_files:
                platforms_list = ", ".join(f"`{p}`" for p in cookie_files.keys())
                return await ctx.send(
                    f"Please specify which cookies to delete.\n\n"
                    f"**Currently configured:** {platforms_list}\n\n"
                    f"**Usage:**\n"
                    f"• `{ctx.clean_prefix}downloadset clearcookies <platform>` - Delete specific platform\n"
                    f"• `{ctx.clean_prefix}downloadset clearcookies all` - Delete ALL cookies"
                )
            else:
                return await ctx.send("❌ No cookies are currently configured.")

        platform = platform.lower()

        if platform == "all":
            # Delete all cookie files
            cookie_files = self._get_all_cookie_files()
            if not cookie_files:
                return await ctx.send("❌ No cookies to delete.")

            deleted = []
            for name, path in cookie_files.items():
                try:
                    path.unlink()
                    deleted.append(name)
                except Exception:
                    pass

            if deleted:
                await ctx.send(
                    f"✅ Deleted cookies for: {', '.join(f'`{d}`' for d in deleted)}"
                )
            else:
                await ctx.send("❌ Failed to delete cookies.")
        else:
            # Delete specific platform cookies
            cookie_path = self._cookies_dir / f"{platform}.txt"

            # Also check legacy path for 'default'
            if not cookie_path.exists() and platform == "default":
                legacy_path = self._cookies_dir.parent / "cookies.txt"
                if legacy_path.exists():
                    cookie_path = legacy_path

            if cookie_path.exists():
                cookie_path.unlink()
                await ctx.send(f"✅ Cookies for **{platform}** deleted.")
            else:
                await ctx.send(f"❌ No cookies found for `{platform}`.")

    @commands.is_owner()
    @download_settings.command(name="cookiestatus", aliases=["cookieinfo"])
    async def cookie_status(self, ctx: commands.Context):
        """
        Check which platform cookies are configured.

        **Note:** This command is owner-only for security.
        """
        import datetime

        cookie_files = self._get_all_cookie_files()

        if not cookie_files:
            embed = discord.Embed(
                title="🍪 Cookie Status",
                description=(
                    "No cookies configured.\n\n"
                    f"**To add cookies:** `{ctx.clean_prefix}downloadset cookies <platform>`\n"
                    f"**Supported platforms:** {', '.join(f'`{p}`' for p in self._supported_platforms)}"
                ),
                color=discord.Color.red(),
            )
            return await ctx.send(embed=embed)

        embed = discord.Embed(
            title="🍪 Cookie Status",
            description=f"**{len(cookie_files)}** cookie file(s) configured:",
            color=discord.Color.green(),
        )

        for platform, path in sorted(cookie_files.items()):
            file_size = path.stat().st_size
            modified_time = path.stat().st_mtime
            modified_dt = datetime.datetime.fromtimestamp(modified_time)

            # Determine which domains this covers
            if platform == "default" or platform == "default (legacy)":
                domains = "All other sites"
            elif platform in self._platform_domains:
                domains = ", ".join(self._platform_domains[platform][:2])
                if len(self._platform_domains[platform]) > 2:
                    domains += ", ..."
            else:
                domains = "Unknown"

            embed.add_field(
                name=f"📁 {platform}",
                value=(
                    f"**Domains:** {domains}\n"
                    f"**Size:** {file_size:,} bytes\n"
                    f"**Updated:** {modified_dt.strftime('%Y-%m-%d %H:%M')}"
                ),
                inline=True,
            )

        embed.set_footer(
            text=(
                "If a platform stops working, cookies may have expired. Re-run "
                f"{ctx.clean_prefix}downloadset cookies <platform>"
            )
        )

        await ctx.send(embed=embed)

    @commands.guild_only()
    @commands.command(name="downloadsupported", aliases=["dlsupported", "dlsites"])
    async def supported_sites(self, ctx: commands.Context):
        """Show a list of commonly supported platforms."""
        cookie_files = self._get_all_cookie_files()
        auto_channels = await self.config.guild(ctx.guild).auto_download_channels()

        def has_cookies(platform: str) -> bool:
            """Check if a platform has cookies configured."""
            return (
                platform in cookie_files
                or "default" in cookie_files
                or "default (legacy)" in cookie_files
            )

        embed = discord.Embed(
            title="Supported Platforms",
            description="This cog uses **yt-dlp** which supports 1000+ sites. Here are some popular ones:",
            color=discord.Color.blue(),
        )

        platforms = [
            f"🎬 **YouTube** - Videos, Shorts, Music {'🍪' if has_cookies('youtube') else ''}",
            f"📸 **Instagram** - Reels, Posts, Stories {'🍪' if has_cookies('instagram') else '⚠️ (needs cookies)'}",
            f"🐦 **X (Twitter)** - Videos, GIFs {'🍪' if has_cookies('twitter') else ''}",
            f"🎵 **TikTok** - Videos {'🍪' if has_cookies('tiktok') else ''}",
            f"🔴 **Reddit** - Video posts {'🍪' if has_cookies('reddit') else ''}",
            f"📘 **Facebook** - Videos, Reels {'🍪' if has_cookies('facebook') else '⚠️ (may need cookies)'}",
            f"💜 **Twitch** - Clips, VODs {'🍪' if has_cookies('twitch') else ''}",
            "🎮 **Streamable** - Videos",
            f"📺 **Vimeo** - Videos {'🍪' if has_cookies('vimeo') else ''}",
            "🎥 **Dailymotion** - Videos",
        ]

        embed.add_field(
            name="Popular Platforms", value="\n".join(platforms), inline=False
        )

        # Show cookie summary
        if cookie_files:
            cookie_list = ", ".join(f"`{p}`" for p in sorted(cookie_files.keys()))
            embed.add_field(
                name="🍪 Cookies Configured", value=cookie_list, inline=False
            )
        else:
            embed.add_field(
                name="⚠️ Authentication Note",
                value=(
                    "Some platforms (Instagram, Facebook) require login. Ask the bot "
                    f"owner to set up cookies with `{ctx.clean_prefix}downloadset cookies <platform>`."
                ),
                inline=False,
            )

        if auto_channels:
            auto_list = ", ".join([f"<#{ch}>" for ch in auto_channels])
            embed.add_field(
                name="🤖 Auto-Download Channels",
                value=f"Links in these channels are auto-downloaded: {auto_list}",
                inline=False,
            )

        embed.set_footer(
            text="Full list: https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md"
        )

        await ctx.send(embed=embed)
