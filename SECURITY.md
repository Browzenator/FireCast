# Security policy

FireCast is designed for trusted home networks. The controller listens on loopback. The Silk receiver uses HTTP on a private network address. Pairing controls access to playback, but the connection is unencrypted. Keep the receiver off public networks and do not forward its port through your router.

Approve only the code displayed on your own TV. Disconnect the receiver or quit FireCast when finished. Protect local folder preferences, thumbnails and generated video copies like the original files.

Plex sign-in belongs on Plex's own site. Avoid sharing authorization URLs, tokens, pairing codes, browser cookies or raw server responses. If you suspect an account credential was exposed, review your authorized devices in Plex and revoke the affected access.

## Report a vulnerability

Use **Security → Report a vulnerability** on the [GitHub security page](https://github.com/Browzenator/FireCast/security) if private reporting is enabled. Otherwise, open a public issue asking the maintainer for a private reporting channel. Keep vulnerability details out of that issue.

In private, include the affected revision, operating system, reproduction steps, expected behavior and observed impact. Use synthetic media. Remove identifying information from logs and screenshots.
