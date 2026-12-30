# reelpost

One command publishes a Reel to Instagram, a Facebook Page, and YouTube Shorts. It can also fill in the TikTok upload form, where you click Post. The same description, hashtags, and thumbnail go to each one.

```bash
reelpost publish clip.mp4 \
  --description "Morning on the canal" \
  --tags berlin,travel \
  --thumbnail cover.jpg \
  --yes
```

The default is all three. `--to instagram`, `--to facebook`, or `--to youtube` posts to one. `--to both` is Instagram and Facebook. `--to all` is the default set. TikTok is only included when you name it: `--to all,tiktok`.

## What you need

- A Meta app with Facebook Login. In development mode, only people with a role on the app can log in. For your own Page, add yourself as an app admin and App Review is not required.
- A Facebook Page you can create content on.
- An Instagram professional account (Business or Creator) linked to that Page, if you want Instagram.
- The video on this machine. Personal Facebook profiles cannot publish Reels through the API.
- For YouTube, a Google Cloud project with the YouTube Data API v3 enabled, and a channel. Custom thumbnails need a phone-verified channel.

Permissions are added as use cases, not typed into the login URL. An app created with no use case has none of them, and Facebook Login then reports `Invalid Scopes`.

In the app dashboard, add or customize these use cases and turn the permissions on:

- **Manage everything on your Page:** `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`, `pages_manage_engagement`, `pages_read_user_content`, `business_management`, `read_insights`
- **Manage messaging and content on Instagram:** `instagram_basic`, `instagram_content_publish`, `instagram_manage_insights`

`pages_show_list` and `business_management` come with the Page use case. The others are optional until you add them. In Development mode, App Review is not required for an admin of the app.

Then allow the local callback. Keep the app in **Development** mode and leave both of these empty:

- **Settings → Basic → App Domains.** This field rejects `localhost` because it has no top-level domain.
- **Facebook Login → Settings → Valid OAuth Redirect URIs.** Facebook already allows `http://localhost` redirects in Development and will not let you add one.

Leave **Client OAuth Login** and **Web OAuth Login** on. The “add this domain to App Domains” message is the generic warning; it does not mean `localhost` belongs in either field. Switching the app to Live removes the automatic localhost redirect.

If the Page role was granted through Business Manager, also add `ads_management` and `ads_read` on the Page use case. Facebook Login for Business grants nothing unless every requested permission is accepted.

## Install

[uv](https://docs.astral.sh/uv/) creates the virtualenv, installs the locked dependencies, and installs reelpost itself:

```bash
uv sync
```

Run commands through uv, or activate `.venv` and call `reelpost` directly:

```bash
uv run reelpost --help
```

Copy `.env.example` to `.env` if you want the app id and secret loaded from the current directory.

## Log in

```bash
export REELPOST_APP_ID=your-app-id
export REELPOST_APP_SECRET=your-app-secret
reelpost auth login
```

If the app uses a Facebook Login for Business configuration, pass `--config-id`. The browser opens Facebook. After you approve access, reelpost stores a Page token in `~/.config/reelpost/config.json` (mode `0600`). The app secret is not saved.

```bash
reelpost accounts
reelpost auth status
```

`reelpost auth logout` deletes that file, and the saved YouTube and TikTok logins. `reelpost auth logout --youtube` or `--tiktok` removes only that one.

## YouTube

YouTube Shorts use a separate Google login. In Google Cloud, create an OAuth client of type Desktop, enable YouTube Data API v3 and YouTube Analytics API, and add this redirect URI:

```text
http://localhost:53683/callback
```

While the app is in testing, add the Google account as a test user. The login asks for `youtube.upload`, `youtube.readonly` and `yt-analytics.readonly`.

```bash
export REELPOST_YOUTUBE_CLIENT_ID=your-client-id
export REELPOST_YOUTUBE_CLIENT_SECRET=your-client-secret
reelpost auth youtube
```

The client secret is not saved. Leave it in the environment so the refresh token can be exchanged later. `reelpost auth login` keeps the YouTube login, and `reelpost auth youtube` keeps the Page login.

```bash
reelpost publish clip.mp4 --to youtube --privacy unlisted --thumbnail cover.jpg --yes
```

`--privacy` is `public` (the default), `unlisted`, or `private`. It applies to YouTube only. A scheduled Short is private until the chosen time, then becomes public, so `--privacy unlisted` cannot be combined with `--schedule`.

YouTube requires a title of at most 100 characters. Without `--title`, reelpost uses the first line of the description. `#Shorts` is added to the YouTube description when it is not already there. It is not added to the Instagram or Facebook caption. Keyword tags are the same words, up to 500 characters.

The default Data API quota is 10,000 units a day, and each video upload costs 1,600, so about 6 uploads a day until Google raises the quota. A 403 on the cover usually means the channel has no verified phone number. Retry it with:

```bash
reelpost thumbnail VIDEO_ID --to youtube --thumbnail cover.jpg --yes
```

To skip the Facebook login, set a Page token yourself:

```bash
export REELPOST_PAGE_ID=...
export REELPOST_PAGE_TOKEN=...
export REELPOST_IG_USER_ID=...
```

## TikTok

TikTok's API keeps every post from an unaudited app private, and does not audit tools made for your own accounts. reelpost uses the TikTok Studio website instead: it fills in the form in a Chrome window, and **you click Post**. It needs Google Chrome and a screen.

```bash
reelpost auth tiktok                                    # once: log in, for example with the QR code
reelpost publish clip.mp4 --to all,tiktok --description "Morning on the canal" --thumbnail cover.jpg --yes
```

- The other platforms are published first. Then the TikTok form shows the same caption and cover, and waits up to 30 minutes for you. Close the window to cancel.
- `--yes` does not click Post on TikTok. You do, unless you add `--tiktok-private-first`.
- `--tiktok-visibility` is `everyone` (the default), `friends`, or `only-you`.
- `--tiktok-private-first` lets you finish on your phone. reelpost clicks Post itself, visible only to you. Then open the post under the lock icon on your profile in the TikTok app, and set its privacy to Everyone. The computer still has to be on for the upload. The click is blocked unless the page says "Only you".
- With `--schedule`, reelpost sets the date and time in the form and you click Schedule instead. TikTok only takes times in steps of 5 minutes, and only offers the next days in its calendar. If TikTok answers with "Continue to post?" and a Post now button, cancel, and click Schedule again once its check of the video is done.
- If the caption, the visibility, or the schedule on the page is not what you asked for, reelpost stops and saves `tiktok-error.png` in `~/.config/reelpost`. This usually means that TikTok changed its page.
- reelpost answers TikTok's cookie banner with "Decline optional cookies", because the banner covers the form.
- TikTok crops the cover to 3:4 in the profile grid, so keep text near the middle.
- The login is a separate Chrome profile in `~/.config/reelpost/tiktok-chrome`. Your own Chrome is not used. Anyone who can read that folder can use the TikTok account.
- The window does not hide that it is automated. If TikTok shows a check, solve it yourself in the window.

## Publish

```bash
reelpost publish clip.mp4 \
  --description "Morning on the canal" \
  --description-file caption.txt \
  --tags berlin,travel \
  --thumbnail cover.jpg \
  --title "Morning canal" \
  --yes
```

Pass either `--description` or `--description-file`. Tags can be comma-separated or repeated, with or without `#`. Tags already written in the description are not added twice. The limit is 30 hashtags and 2200 characters.

`--title` is sent to YouTube and Facebook. Without it, YouTube uses the first line of the description, shortened to 100 characters. `--collaborators natgeo,someuser` invites up to three public Instagram accounts. `--place-id` tags a location Page. `--ai-generated` sets Meta’s AI label and YouTube’s synthetic-media flag. `--reels-tab-only` keeps the Instagram Reel off the profile feed. `--privacy` is YouTube only.

Check a file without uploading:

```bash
reelpost check clip.mp4 --thumbnail cover.jpg --tags berlin
```

`--dry-run` prints the same plan, including the saved Page name, and does not upload.

### Thumbnail

- Facebook and YouTube receive the image file as the cover.
- Instagram cannot take a local file. Meta downloads `cover_url` itself. A local `--thumbnail` is served through a short-lived `cloudflared` tunnel (`https://*.trycloudflare.com`) until processing finishes. The cover image is briefly public. reelpost downloads the cover from that URL before the first upload, and publishes nothing on any platform if it does not work.
- `--thumbnail-url https://...` skips the tunnel when the URL is already a public JPEG. It must be `https`. YouTube still downloads that image and uploads it.
- `--thumb-offset-ms 1500` picks an Instagram frame when you have no image. Facebook and YouTube still need `--thumbnail` if you want a custom cover.

Meta's upload server rejects some valid videos with "Request processing failed". reelpost then lets Instagram download the original file through the same kind of tunnel, at a random address, until it has been processed. This can take 5 minutes.

`cloudflared` is required only for a local Instagram cover and for that second attempt. It is already installed on this machine.

JPEG, PNG, and WebP are accepted. PNG and WebP are converted to JPEG. The file is kept small enough for every selected platform: 8 MB for Instagram, 10 MB for Facebook, and 2 MB for YouTube. With all three selected, that means 2 MB. A 9:16 image avoids cropping.

### Your own tunnel

`trycloudflare.com` addresses are free but sometimes never start working. With a domain on Cloudflare, use a tunnel of your own instead. It runs only while a post is published.

```bash
cloudflared tunnel login                                   # choose the domain in the browser
cloudflared tunnel create reelpost
cloudflared tunnel route dns reelpost reelpost-cover.example.com
cloudflared tunnel token reelpost                          # prints a secret
```

Set `REELPOST_TUNNEL_HOSTNAME` to the host name and `REELPOST_TUNNEL_TOKEN` to the token. Do not put Cloudflare Access in front of that host name: Meta has to download the image without logging in. Publish one post at a time, because every run uses the same address.

### Schedule

Instagram cannot be scheduled. Facebook, YouTube, and TikTok can, together or alone. On TikTok you click Schedule yourself:

```bash
reelpost publish clip.mp4 \
  --to facebook,youtube \
  --schedule 2026-10-29T09:00+01:00 \
  --description "Tomorrow" \
  --thumbnail cover.jpg \
  --yes
```

A time with no zone uses this computer’s local timezone. The slot has to be at least 10 minutes ahead and within 6 months.

### One platform fails

If a selected account is not logged in, nothing is published. After that, Facebook is attempted first, then Instagram, then YouTube. If one upload fails, the others still run. The command exits with status 1 when any side fails. A cover that fails after the video is published can be retried:

```bash
reelpost thumbnail VIDEO_ID --thumbnail cover.jpg --yes
reelpost thumbnail VIDEO_ID --to youtube --thumbnail cover.jpg --yes
```

## Video rules

The command checks these before it uploads. If any selected target would reject the file, nothing is published.

| | Instagram | Facebook Page | YouTube Shorts |
| --- | --- | --- | --- |
| Length | 3 seconds–15 minutes | 3 seconds or longer | 1 second–3 minutes |
| File size | 300 MB | | |
| Picture | moov atom at the front of the file | at least 540×960, aspect from 9:16 to 16:9 | vertical or square |
| Recommended | 1080×1920, H.264 or HEVC, AAC | 1080×1920, 24–60 fps | 1080×1920 |

Meta's guide still limits Facebook Reels to 90 seconds, but its API has accepted a longer draft. reelpost only warns above 90 seconds.

If Instagram complains about the moov atom:

```bash
ffmpeg -i input.mp4 -c copy -movflags +faststart output.mp4
```

Instagram allows 50 API posts per account per rolling 24 hours. Facebook allows 30. reelpost reads the Instagram quota before uploading and stops if it is used up.

## MCP server

`reelpost-mcp` lets an AI client use reelpost over stdio. Every command is a tool: `auth_status`, `auth_login`, `auth_youtube`, `auth_tiktok`, `auth_logout`, `accounts`, `check`, `publish`, and `thumbnail`. `publish_status` is the only extra one.

```json
{
  "mcpServers": {
    "reelpost": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/reelpost", "reelpost-mcp"]
    }
  }
}
```

- Run it on the machine that has the videos and a browser. The login tools open that browser.
- It uses the same saved login as the command line, and loads `.env` from the `--directory` folder.
- `publish` and `thumbnail` refuse to change anything unless `yes` is true. The client is told to show you a `dry_run` plan first, but nothing forces it to, so keep your client's approval prompt on for these two.
- `publish` answers within 4 minutes, because some clients give up after 5. If it is still working it returns a `job`, and `publish_status` waits for the rest. The publish goes on even if the client disconnects in between. Results stay in `~/.config/reelpost/jobs` for a week.
- App ids, secrets, and the Graph version are not tool options. Set them in the environment. `--paste` is only on the command line.

### One server for several machines

The server can run on one machine that is always on, while clients elsewhere reach it, for example over SSH. The videos are then often somewhere else. Set `REELPOST_FETCH_COMMAND` to a command that gets a path as its last argument and writes that file to stdout:

```bash
REELPOST_FETCH_COMMAND="ssh -T -i /home/me/.ssh/reelpost_files files.example"
```

reelpost runs it only for a video or cover that is not on its own machine, and keeps the copy for a day in `~/.config/reelpost/fetched`. A client chooses the path, and `ssh` hands it to a shell on the other machine. Give that key a forced command (`command="...",restrict` in `authorized_keys`) that reads the path from `SSH_ORIGINAL_COMMAND` and serves only the folder you mean to share.

On Linux without a screen, TikTok needs a virtual desktop. Set `DISPLAY` to it, and look at that desktop to log in.

## Tests

```bash
uv run python -m unittest discover -s tests -v
```
