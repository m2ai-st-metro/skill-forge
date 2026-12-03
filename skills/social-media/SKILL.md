---
name: social-media
status: cold
archived: 2026-11-26 (Matthew: Late not used in about a year; Late merged into another company)
description: Posts, schedules, and manages social media through the Late API (getlate.dev) across 13 platforms (LinkedIn, X/Twitter, Instagram, Facebook, TikTok, YouTube, Bluesky, Threads, Reddit, and more), including account health, media upload, queues, analytics, DMs, and comments. Use when Matthew asks to post, schedule, or draft a social post, check his queue, DMs, or comments, pull post or follower analytics, or connect a social account.
---
# Social Media Automation (Late API)

Late (getlate.dev) is the scheduling and publishing backend.

## Auth and base URL

```bash
source ~/.env.shared
LATE_API_KEY=$(echo -n "$LATE_API_KEY" | tr -d '[:space:]')   # sk_ + 64 hex chars
BASE=https://getlate.dev/api/v1
# every request: -H "Authorization: Bearer $LATE_API_KEY"
```

## Connected account (cached)

| Platform | Name | Account ID | Profile ID |
|----------|------|-----------|------------|
| linkedin | Matthew Snow | `69a62fa6dc8cab9432b3af43` | `69307d5917ae536e6724009a` |

Before scheduling, confirm the account is live with `GET /accounts/{id}/health`. `GET /accounts`
lists any others.

Platform API values: `twitter`, `instagram`, `facebook`, `linkedin`, `tiktok`, `youtube`,
`pinterest`, `reddit`, `bluesky`, `threads`, `googlebusiness`, `telegram`, `snapchat`.

## Approval gate

Publishing, replying to DMs/comments, and unpublishing are public side effects. Show Matthew a
preview (text, image, platforms, time) and get an explicit yes before any of them. Never send
`publishNow: true` without that confirmation, including when he says "post this"; for scheduled
posts, confirm the time and platforms. Some agents that load this skill (e.g. Starscream) are
read-only; follow the agent's own boundaries.

## Creating a post

```bash
curl -X POST $BASE/posts -H "Authorization: Bearer $LATE_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "content": "Post text here",
    "scheduledFor": "2026-03-01T12:00:00",
    "timezone": "America/New_York",
    "mediaItems": [{"url": "{publicUrl}", "type": "image"}],
    "platforms": [{"platform": "linkedin", "accountId": "69a62fa6dc8cab9432b3af43"}]
  }'
```

Swap `scheduledFor` for `publishNow: true` (after approval) or `queuedFromProfile` (queue slot).
Per-platform text, TikTok consent fields, and other options are in the reference.

## Media upload

1. `POST $BASE/media` with JSON `{"filename": "image.png", "contentType": "image/png", "size": 123456}`
   returns `{uploadUrl, publicUrl}` (POST, not GET).
2. `curl -X PUT "{uploadUrl}" -H "Content-Type: image/png" --upload-file image.png`
3. Attach `publicUrl` in the post's `mediaItems` field.

Two gotchas: the field is `mediaItems` (`media` or `mediaIds` silently drop the attachment), and
step 2 has to use `curl --upload-file`. The presigned host (`media.zernio.com`) enforces S3 SigV4,
so a hand-rolled PUT from urllib/fetch/an SDK fails on missing `x-amz-*` headers.

## LinkedIn posts

Every LinkedIn post goes through, in order:
1. Quality check against [references/voice-guide.md](references/voice-guide.md); rewrite until it passes.
2. Image: banana-maker skill (flash model, 1:1), a visual metaphor for the post's core idea, attached via the media upload flow.
3. Preview text + image to Matthew and wait for explicit confirmation before scheduling.

No LinkedIn post goes out without a passing quality check and an attached image.

## Other operations

Full endpoint list (profiles, OAuth connect, post retry/unpublish/bulk CSV, queues, analytics,
inbox, webhooks, usage/logs, status codes): [references/api-reference.md](references/api-reference.md).
Common mappings: "check my DMs" → `GET /messages/conversations`; "how did my post do" → `/analytics`
(per-post analytics returns 402 until the paid add-on is bought); "what's in my queue" →
`GET /queue` + `/queue/preview`; "connect my Bluesky" → `GET /connect/bluesky?profileId=...` and
hand Matthew the `authUrl`.
