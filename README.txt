TELEGRAM AUTO THUMBNAIL BOT

1) Create a bot with @BotFather and copy its token.
2) Add the bot as an administrator in BOTH channels.
   - Source channel: allow it to receive channel posts (admin membership).
   - Destination channel: allow it to post messages.
3) Get channel IDs. For public channels you can use @channelusername; this
   project currently expects numeric IDs, usually like -1001234567890.
4) On Render, create a Background Worker from this project/repository.
5) Add these environment variables:
   BOT_TOKEN
   SOURCE_CHANNEL_ID
   DESTINATION_CHANNEL_ID
   DIRECT_SEARCH_URL
   GROUP_URL
   MAIN_CHANNEL_URL
   DB_PATH=/var/data/seen_posts.db
6) Use requirements.txt and start command: python bot.py

IMPORTANT:
- This bot downloads only Telegram's already-attached thumbnail image, never
  the video file itself.
- If Telegram did not attach a thumbnail, the bot skips that post.
- The title parser removes the year and common quality/codec tags. Review
  results because automatic title extraction can occasionally need tuning.
- Duplicate protection is based on the normalized full caption. The Render
  persistent disk in render.yaml keeps the SQLite history across restarts.
- Telegram does not let bots choose inline-button colors; appearance depends
  on the user's Telegram theme.
- Keep BOT_TOKEN private. Never share it in chat or commit it to GitHub.
