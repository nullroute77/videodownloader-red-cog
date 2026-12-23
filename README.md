# VideoDownloader

A cog for [Red-DiscordBot](https://github.com/Cog-Creators/Red-DiscordBot) that uses
[yt-dlp](https://github.com/yt-dlp/yt-dlp) to download videos and upload them to Discord.
It supports YouTube, Instagram, X/Twitter, TikTok, Reddit, Facebook, Twitch, Vimeo,
and many other sites supported by yt-dlp.

`[p]` in the examples below means your bot's configured command prefix.

## Features

- Download a video with `[p]download <url>`.
- Prefer English audio on YouTube, including regional English tracks. If no
  English track is labeled and available, use yt-dlp's usual audio selection.
- Automatically download supported links posted in selected channels (up to three links per message).
- Configure duration, file-size, cooldown, and channel limits per server.
- Store separate Netscape-format cookie files for sites that require authentication.
- Optionally delete successful command messages.
- Show only the video title in the result embed, linked to the original post.
- Prefer video codecs in this order: HEVC/H.265, H.264, then VP9, with other
  codecs used only as a final fallback.
- Recognize Instagram's codec-unknown progressive MP4 copies as compatibility
  candidates before selecting a known VP9 DASH stream.
- Automatically retry lower-quality source formats when the preferred download
  is too large for the server's Discord upload limit.

## Requirements

- Red-DiscordBot 3.5 running on a supported Python version.
- `yt-dlp` with its default dependencies. The optional `curl-cffi` extra improves
  compatibility with sites that require browser impersonation.
- The `ffmpeg` and `ffprobe` executables for merging and converting streams.
- A supported JavaScript runtime for full YouTube support. yt-dlp recommends
  [Deno](https://docs.deno.com/runtime/getting_started/installation/).

The included Docker image installs all of the yt-dlp-specific requirements:

- `yt-dlp[default,curl-cffi]`, including the matching `yt-dlp-ejs` scripts
- FFmpeg/ffprobe
- Deno 2.8.0

The image includes `redbot-update` in Python's system scripts directory. Pelican
or Pterodactyl still needs to provision Red itself separately.

### Build the Docker image

Run this from the repository root:

```bash
docker build \
  --file docker/Dockerfile \
  --tag red-yt-dlp:latest \
  docker
```

The build checks that yt-dlp can be imported and that FFmpeg and Deno are executable.
Rebuild the image periodically to pick up yt-dlp extractor updates.

### Published image

The GitHub Actions workflow builds Linux AMD64 and ARM64 images every Monday at
00:00 UTC and publishes them to GitHub Container Registry:

```bash
docker pull ghcr.io/<github-owner>/red-yt-dlp:latest
```

The workflow can also be started manually from the repository's **Actions** tab. GitHub
packages are private by default for some accounts; make the package public if it should
be pullable without authentication.

### Install requirements without Docker

Install the Python dependency in the same environment as Red:

```bash
python -m pip install --upgrade "yt-dlp[default,curl-cffi]"
```

Then install FFmpeg and Deno using their platform-specific instructions. The FFmpeg
requirement is the command-line program, not a Python package.

## Install the cog

Load Red's Downloader cog, add this GitHub repository, and install VideoDownloader:

```text
[p]load downloader
[p]repo add red-yt-dlp https://github.com/<github-owner>/<repository-name>
[p]cog install red-yt-dlp videodownloader
[p]load videodownloader
```

For local development, add the repository root as a cog path and load the package
directly:

```text
[p]addpath /absolute/path/to/repository
[p]load videodownloader
```

## Commands

### User commands

| Command | Aliases | Description |
| --- | --- | --- |
| `[p]download <url>` | `dl`, `vid`, `video` | Download one video and upload it to Discord. |
| `[p]downloadsupported` | `dlsupported`, `dlsites` | Show popular supported platforms, configured cookies, and auto-download channels. |

`download` is server-only. Server admins and configured Red moderators bypass the
per-user cooldown.

### Server settings

These commands require a Red admin role or the **Manage Server** permission.

| Command | Description |
| --- | --- |
| `[p]downloadset` | Show the server's current settings. |
| `[p]downloadset maxduration <minutes>` | Set the duration limit from 1 to 60 minutes. |
| `[p]downloadset maxsize <MB>` | Set the configured size limit from 1 to 500 MB; Discord's lower upload limit still applies. |
| `[p]downloadset cooldown <seconds>` | Set the per-user cooldown from 0 to 3600 seconds. |
| `[p]downloadset deletecommand <true|false>` | Toggle deletion of a successful download command. |
| `[p]downloadset addchannel <channel>` | Add a channel to the manual-download allowlist. |
| `[p]downloadset removechannel <channel>` | Remove a channel from the manual-download allowlist. |
| `[p]downloadset clearchannels` | Allow manual downloads in every channel. |
| `[p]downloadset autochannel <channel>` | Enable automatic link downloads in a channel. |
| `[p]downloadset removeauto <channel>` | Disable automatic link downloads in a channel. |
| `[p]downloadset clearauto` | Disable automatic downloads in every channel. |

Default settings are a 10-minute duration, 20 MB configured file size, 30-second
cooldown, all channels allowed for manual downloads, no auto-download channels, and
command deletion disabled.

In an auto-download channel, the cog checks messages for its known platform domains,
processes at most three links, and deletes the original message after at least one
successful upload.

### Cookie management

These subcommands are bot-owner only because exported browser cookies are sensitive.

| Command | Description |
| --- | --- |
| `[p]downloadset cookies [platform]` | List cookie targets or upload a cookie file for one target. |
| `[p]downloadset cookiestatus` | Show which cookie files are stored and when they were updated. |
| `[p]downloadset clearcookies <platform|all>` | Delete one cookie file or all stored cookie files. |

Supported cookie targets are `instagram`, `twitter`, `reddit`, `facebook`, `tiktok`,
`youtube`, `twitch`, `vimeo`, `bilibili`, and `default`. Platform-specific cookies take
priority; `default` is the fallback for other sites. The upload must be a Netscape
cookies text file with a `.txt` filename. Cookies are stored in the cog's Red data
directory and should be treated like account credentials.

## Discord upload limits

The configured `maxsize` cannot raise Discord's own per-file limit. The cog uses the
lower of your configured limit and the server allowance. These are the baseline
allowances, updated for Discord's [20 MB free upload limit](https://support.discord.com/hc/en-us/articles/25444343291031-File-Attachments-FAQ):

| Server boost tier | Baseline allowance |
| --- | ---: |
| None or Level 1 | 20 MiB |
| Level 2 | 50 MiB |
| Level 3 | 100 MiB |

Older discord.py versions may still report a 10 MiB limit; the cog uses the updated
baseline in that case. Higher allowances reported by discord.py are also accepted.
Run `[p]downloadset` to see both your configured and effective upload limits.
Existing settings are preserved: if your server was configured for 10 MB, run
`[p]downloadset maxsize 20` to raise it.

Discord can apply a different limit in some contexts or experiments, so an upload may
still be rejected by the API. The cog keeps its status message until the upload succeeds
and reports a clean error if Discord returns `413 Payload Too Large`.

## Bot permissions and intents

The bot needs **View Channel**, **Send Messages**, **Embed Links**, and **Attach Files**
where downloads are used. Grant **Manage Messages** if command or auto-download source
messages should be deleted. Red also needs access to message content for prefix commands
and automatic link detection.

## Troubleshooting

### "yt-dlp is not installed"

Install yt-dlp in Red's Python environment or rebuild/redeploy the included image. A
package installed into a different virtual environment will not be visible to the cog.

### A site suddenly stops downloading

Rebuild the image or update `yt-dlp[default,curl-cffi]`. Site extractors change often.
Private, age-restricted, or login-protected media may also need fresh platform cookies.

### Red exits on startup with `FileNotFoundError: /usr/local/bin/redbot-update`

Red checks for the updater when announcing a newer release. A user installation
under `/home/container/.local` can leave the system executable missing. Changing
`PATH` alone does not affect this lookup.

Build and publish the updated image, then have Pelican pull it and recreate
the bot container with its existing data volume. For the published image, run
**Build and publish Docker image** from GitHub Actions after the fix is on the
selected branch. A cog reload cannot replace the container image.

To verify the fix in a shell inside the new container, run
`python -c "import redbot_update; print(redbot_update.find_redbot_update_bin())"`.
The expected output is `/usr/local/bin/redbot-update`.

### YouTube reports a JavaScript challenge or runtime error

Confirm that both the EJS dependency and Deno are available:

```bash
python -c "import yt_dlp"
deno --version
```

The included image provides both. A plain `pip install yt-dlp` may omit the EJS scripts,
so use the `default` extra shown above.

### Downloads fail while merging or converting

Run `ffmpeg -version` and `ffprobe -version` as the same user that runs Red. Both must be
available on `PATH`.

### Authentication stops working

Cookies expire or can be invalidated by the source site. Replace the affected file with
`[p]downloadset cookies <platform>` and never post exported cookies in a public channel.

For yt-dlp's complete extractor list, see its
[supported-sites documentation](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md).

## License

This project is licensed under the [MIT License](LICENSE).
