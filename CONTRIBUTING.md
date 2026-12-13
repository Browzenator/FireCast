# Contributing to FireCast

Keep a fresh checkout usable on Windows with Python's standard library. The controller and browser receiver should work independently of Plex.

## Run the checks

Install Python 3.10 or newer, FFmpeg with ffprobe, and Node.js for the JavaScript syntax check. From the repository root, run the following in PowerShell.

```powershell
Set-Location FireCast
python -B -m unittest discover -v
Get-ChildItem -Filter '*.js' -File | ForEach-Object { node --check $_.FullName }
```

Use generated media in temporary folders and mock Plex requests. Tests should run without signing in, accessing a user's library or playing video on a real TV.

## Submit a change

- Keep the pull request focused. Describe the user-visible problem, your change and the tests you ran.
- For playback changes, include the tested receiver, resolution, codec and result. Distinguish browser simulations from physical device tests.
- Cover the failure path. Check what happens when a file changes, a player disconnects or Plex becomes unavailable.
- Review the staged diff for personal filenames, private addresses, local configuration, sign-in details and media. Use synthetic examples for screenshots.

Use [the security policy](SECURITY.md) for sensitive reports.
