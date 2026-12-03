# Late API endpoint reference

Base: `https://getlate.dev/api/v1` (`$BASE`). Every request sends `Authorization: Bearer $LATE_API_KEY`;
JSON bodies also send `Content-Type: application/json`.

## Profiles and accounts

| Method + path | Purpose |
|---|---|
| `POST /profiles` `{name, description}` | Create profile |
| `GET /profiles`, `GET/PATCH/DELETE /profiles/{id}` | List / get / update / delete |
| `GET /accounts` | List connected accounts |
| `GET /accounts/health`, `GET /accounts/{id}/health` | Token/connection health |
| `GET /accounts/{id}/followers` | Follower stats |
| `GET /connect/{platform}?profileId={profileId}` | Returns `{authUrl}`; Matthew opens it in a browser to authorize |

## Posts

| Method + path | Purpose |
|---|---|
| `POST /posts` | Create (draft, `scheduledFor`, `queuedFromProfile`, or `publishNow`) |
| `GET /posts?limit=20&offset=0` | List, paginated |
| `GET/PATCH/DELETE /posts/{id}` | PATCH/DELETE only work on draft or scheduled posts |
| `POST /posts/{id}/retry` | Retry a failed post |
| `POST /posts/{id}/unpublish` | Delete from the platforms (public side effect) |
| `POST /posts/bulk-upload` (`-F "file=@posts.csv"`) | Bulk CSV upload |

Optional `POST /posts` fields: `title`, `tags` (YouTube: 100 chars/tag, 500 combined), `hashtags`,
`mentions`, `crosspostingEnabled` (default true), `metadata`, and per-platform overrides:

```json
"customContent": {
  "twitter":  { "content": "Shorter version" },
  "linkedin": { "content": "Longer version" }
}
```

TikTok requires consent fields:

```json
"tiktokSettings": {
  "draft": false, "privacyLevel": "PUBLIC_TO_EVERYONE", "allowComment": true,
  "contentPreviewConfirmed": true, "expressConsentGiven": true
}
```

`mediaItems` accepts `{"type": "image"|"video", "url": "..."}` entries, either from the upload flow
in SKILL.md or any public URL.

## Queue (auto-scheduling)

| Method + path | Purpose |
|---|---|
| `POST /queue` `{profileId, slots: [...]}` | Create recurring slots |
| `GET /queue` | List queues |
| `GET /queue/next`, `GET /queue/preview` | Next slot / upcoming schedule |

Posts created with `queuedFromProfile` instead of `scheduledFor` fill the next open slot.

## Analytics

All take `?accountId=...`: `GET /analytics` (post metrics), `GET /analytics/followers`,
`GET /analytics/linkedin/aggregate`, `GET /analytics/youtube/daily-views`.
Per-post analytics is a paid add-on and returns HTTP 402 until purchased; report that gap rather
than working around it.

## Inbox

| Method + path | Purpose |
|---|---|
| `GET /messages/conversations`, `GET /messages/conversations/{id}` | DMs |
| `POST /messages/conversations/{id}` `{message}` | Reply to DM (sends a message) |
| `GET /comments` | Comments on posts |
| `POST /comments/{id}/reply` `{message}` | Reply to comment (public) |

## Webhooks, usage, logs

`POST /webhooks` `{url, events: ["post.published", "post.failed"]}`, `GET /webhooks`,
`GET /webhooks/logs`, `GET /usage` (plan limits), `GET /api-keys`, `GET /logs/connections`,
`GET /logs/posts`.

## Status codes

201 created, 400 validation failure, 401 bad/missing key, 409 duplicate content within 24h,
429 rate limited.
