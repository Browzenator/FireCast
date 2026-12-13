# FireCast playback guide

Stream a file from a Windows PC to a Fire TV using Amazon Silk or send indexed videos to the Plex app. Keep the PC awake and the launcher window open. You can keep editing while the TV plays.

## First connection with Silk

1. Put the PC and Fire TV on the same trusted home network. The PC can use Ethernet. Double-click **Start-FireCast.cmd** in the folder above this one. If Windows asks to allow network access, use your trusted private network only.
2. On the Fire TV, open **Internet** (Amazon Silk). In the address bar enter the full **http://** address shown in **Connect Fire TV** on the PC. Bookmark it with Silk for reuse. A four-digit code appears on the TV.
3. Click the matching code on the PC. Pick a video and click **Cast to Fire TV**. If you clicked Cast before connecting, selecting the matching code also starts the video.
4. Press **Select** on the remote for fullscreen while on the pairing screen, or to start playback if Silk prompts. During playback, move the pointer to show controls and the fullscreen button. Left and right skip ten seconds when Silk passes the keys through.

The controller normally opens at http://127.0.0.1:8787/. FireCast tries ports 8788 through 8790 if the default is busy. Use the PC address printed in the launcher and the separate **Connect Fire TV** address in Silk. If the PC changes networks or gets a new address, relaunch and update the bookmark.

## Connect with Plex

1. Install [Plex Media Server](https://www.plex.tv/media-server-downloads/) on the same PC as FireCast. To play your own renders, create an **Other Videos** library, add the folder of finished exports and let Plex index it. Keep private work out of any shared library.
2. Sign in to Plex on Fire TV with access to the library. Keep the app open and allow remote control if the setting is available.
3. Launch FireCast, select **Plex** and choose **Sign in with Plex**. Finish on Plex's website. Choose your TV by name and select the library. The refresh icon updates both lists.
4. Choose **Plex library** to search and play titles. **Scan library** asks the server to look for new files. Allow time for indexing, then click **Search** again. Use **+ Queue** to add up to 100 videos, reorder them with the arrows and click **Play queue**. This tab keeps the queue until you clear it, disconnect or reload.
5. For a recent local video use **Open file** and **Play on Plex**. FireCast checks the 2,000 newest entries in your selected library for a single, exact file match. Multiple versions and multipart entries are skipped. Search in Plex for older entries or use Silk for an exact cut that Plex groups with others.

Player controls send previous, resume, pause, stop and next commands to the selected player. Plex manages video quality and may transcode the video. Disconnecting or quitting clears the local sign-in and can leave Plex playback running. Closing the tab alone leaves FireCast running. To revoke account access, use Plex's authorized device settings.

Plex linking requires internet access. Sign-in tokens stay in memory in the local FireCast process. The integration uses the local Plex server on its default port 32400 and requires a player that supports Plex Companion through that server. Older players requiring direct control or a separate delegated token may not work.

## Finding videos and using the Silk player

- **Open file** reads a video from any local drive. Alternatively, drop one file onto the launcher in Explorer. Dropping directly into the browser creates a temporary local copy, so use Open file for large videos.
- Use **Folders** and **Add folder** to remember a local video directory and its subfolders. **Forget** removes the saved location and keeps all files intact. These choices are separate from Plex and stored in `tmp/FireCast/folders.json` next to the launcher.
- The list includes videos under exports, Forge workspace exports, and assembled project videos when these folders are beside the launcher. Search by filename or folder. Click the refresh icon to pick up new renders.
- **PC preview** plays locally. **Cast to Fire TV** starts the selected file on TV from the beginning. You can preview another file privately while the TV keeps playing.
- Leave **Auto** selected. It plays suitable HD MP4s directly, prepares a 4K optimized copy for larger frames and converts other files to a compatible MP4 up to 1080p. The first conversion can take a few minutes. The PC shows progress, and playback starts when the copy is ready.
- If the receiver reports an error or the video stops advancing for 14 seconds, Auto retries once with a copy up to 1080p. It resumes near the last reported position. Pausing or waiting for Select does not trigger a retry. A 4K playback failure makes Auto prefer 1080p for the rest of that pairing.
- For manual control, **Original** streams the file unchanged. **4K optimized** preserves up to 3840 x 2160 with a 16 Mbps video rate limit. **1080p** caps the resolution at 1920 x 1080. These manual options stay at your chosen quality. Actual playback and output resolution depend on Silk, the Fire TV, your display and network.
- Both converted formats use H.264 MP4 up to 30 fps with stereo AAC if audio exists. They use the first video and audio tracks. Embedded subtitles and extra tracks are omitted.
- The Fire TV panel on the PC provides pause, play, seek, video volume, loop and stop. Use your remote for the TV's own speaker volume. **Stop** keeps the connection. **Disconnect** ends it. The power button quits FireCast. Closing only the browser tab leaves the server running.

## If the TV page will not open

Check the full address and port in the Silk address bar. Both devices need to be able to reach each other. Guest Wi-Fi, client isolation, VPNs and Windows Firewall can prevent connections. Check the trusted private network permission for the Python program you used to start FireCast. There is no need to forward a router port. If the PC has several network adapters, set the FIRECAST_IP environment variable to the PC's home-network IPv4 address before launching.

## Installation and privacy

The included launcher and FireCast folder stay together. Extract both before using a downloaded ZIP. The Windows PC needs Python 3.10 or newer with Tk and the python or py command. FFmpeg and ffprobe on PATH enable thumbnails, media details and compatible copies. Silk mode needs a working Amazon Silk browser and runs without pip installs, accounts, sideloading or a SlopWorks server.

The controller listens on loopback. The receiver listens on one private IPv4 address on the selected TCP port. Any device that reaches that address can request a code. Only approve a code shown on your own TV. The receiver gets the selected stream and its title after pairing. Traffic uses local HTTP without encryption. Use it only on a trusted home network. The app leaves firewall settings alone and keeps videos on your PC.

Generated previews and compatible files are cached under tmp\FireCast beside the launcher. They can be removed after quitting. Your source videos are never replaced. Run the local test suite from this FireCast folder with `python -B -m unittest -v`.
