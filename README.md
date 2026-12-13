# FireCast

Play videos from a Windows PC on a Fire TV. Keep editing on your PC while the TV plays the selected video, or use FireCast to send a queue of videos to a Plex player by name.

**[Download the Windows source ZIP](https://github.com/Browzenator/FireCast/archive/refs/heads/main.zip)** · [First run](#first-run) · [Plex setup](#use-plex) · [Troubleshooting](#troubleshooting)

![FireCast desktop controller with video preview, playback settings and video list](docs/controller.png)

## First run

1. Install [Python 3.10 or newer](https://www.python.org/downloads/windows/) with Tk and the Python launcher. For thumbnails, media details, and automatic conversion, install [FFmpeg](https://ffmpeg.org/download.html) and put both `ffmpeg` and `ffprobe` on your PATH.
2. Extract the ZIP. Keep **Start-FireCast.cmd** beside the **FireCast** folder. Double-click the launcher and leave its window open while watching.
3. Select **Open file** for one video or **Folders** to remember folders on this PC. Keep the PC awake and connect both devices to the same trusted home network.

No Python packages are required. Choose how to play based on where your video lives.

| You want to play | Use | What the TV needs |
| --- | --- | --- |
| A file on this PC, including a brand-new render | Silk | Amazon Silk and a four-digit pairing code |
| Videos already indexed by Plex, individually or in a queue | Plex | A signed-in Plex app with remote control support |

## Use Silk

1. On Fire TV, open **Internet** (Amazon Silk). Enter the TV address displayed by FireCast on the PC. Bookmark it for next time.
2. Click the matching four-digit code on the PC. Only approve a code you can see on your own TV.
3. Select a video, leave **Auto** selected, and click **Cast to Fire TV**. Press **Select** on the TV remote if Silk asks to start playback.

**Auto** streams suitable MP4s directly and prepares a separate H.264 copy when needed. It can keep a 4K source at up to 3840 × 2160 with a 16 Mbps video rate limit. If playback fails or stalls, it can retry at up to 1080p near the last reported position. The first conversion takes time. The PC caches prepared copies and keeps the original intact.

Choose **Original** for unchanged playback, **4K optimized** for a lower bitrate, or **1080p** for older displays. Actual output depends on the device, browser, display and network. [See the playback guide](FireCast/README.md) for controls and conversion details.

## Use Plex

1. Set up [Plex Media Server](https://www.plex.tv/media-server-downloads/) on the **same PC** as FireCast. Add the video folder to a Plex video library and let the server finish scanning.
2. Open Plex on the Fire TV. Sign in to an account with access to that library and enable remote control if the app offers that setting.
3. Select **Plex** in FireCast. Complete sign-in on Plex's website, then choose your player and library by name.
4. Choose **Plex library** to search titles, request a new scan, or queue up to 100 videos. Use the arrows to reorder them and click **Play queue**. The queue stays in this tab until you clear it, disconnect or reload.

For a recent export, select **Open file** and click **Play on Plex**. FireCast checks for the exact file path among the 2,000 newest entries in the selected library. Use library search for older videos. If Plex groups several versions together, use Silk to guarantee the exact cut.

Plex manages playback quality. The Silk conversion settings apply only to the browser receiver. Adding a folder to FireCast does not add it to Plex. If your file has not been indexed yet, use Silk to watch it immediately.

The optional Plex integration uses Plex Companion. It requires no legacy server plug-in. It has been tested with simulated Plex responses. Physical Fire TV playback needs device testing. Players that require a separate delegated token or direct player connection may be unavailable. FireCast is an independent project, unaffiliated with Plex or Amazon.

## Troubleshooting

- **PC tab closed?** While the launcher is running, reopen [the controller](http://127.0.0.1:8787/). If port 8787 is busy, FireCast tries 8788 through 8790. Check the launcher for the current PC address. Use the separate TV address for Silk.
- **TV page won't load?** Check the address and port, keep both devices off isolated guest networks, and check private-network access for Python in Windows Firewall. Refresh the bookmark if the PC's address changes.
- **Plex player missing?** Keep the TV app open, check that the server and player are signed in and reachable, then refresh the player list. See [Plex Companion troubleshooting](https://support.plex.tv/articles/201812803-plex-companion-remote-control-issues/).

## Privacy

Silk mode needs no account. The controller stays on the PC. The paired browser receives the selected title and video over unencrypted local HTTP. Use a trusted network and keep the receiver port off the public internet. FireCast stores folder choices and cached media locally.

Plex is optional. Linking uses Plex's online sign-in service. FireCast keeps Plex credentials in memory for the session. Quit FireCast to end the local session. Closing the controller tab alone leaves the server running.

[Contribute](CONTRIBUTING.md) · [Report a security issue](SECURITY.md) · [MIT license](LICENSE)
