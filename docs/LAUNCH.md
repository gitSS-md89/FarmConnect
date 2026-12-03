# Farm Hand — launch guide

Every step you need to take the app from this repo to the stores. Code-side work is done; everything here needs your accounts.

## 1. Services to create (all have free tiers to start)

| Service | What for | What you copy back |
| --- | --- | --- |
| MongoDB Atlas | Database | `MONGO_URL` (Network Access: allow 0.0.0.0/0 or Render's egress IPs) |
| Google AI Studio | AI assistant | `GEMINI_API_KEY` |
| Google Cloud Console → Credentials | Google sign-in | 3 OAuth client IDs: Web, Android (package `com.somu.farmhand` + SHA-1 from `eas credentials`), iOS (bundle `com.somu.farmhand`) |
| Cloudflare R2 (or AWS S3) | Photos | bucket name, endpoint, access key + secret, public bucket URL |
| Resend | Password-reset emails | `RESEND_API_KEY`, verified sender domain for `EMAIL_FROM` |
| Sentry (optional) | Crash reports | `SENTRY_DSN` |
| Render | Hosting API + web app | — |

Change `com.somu.farmhand` in `frontend/app.json` first if you want a different app ID. It can't be changed after the first store upload.

## 2. Deploy the backend and web app

1. Merge `launch-readiness` into `main`.
2. Render → New → Blueprint → pick the repo. `render.yaml` creates `farmhand-api` and `farmhand-web`. Fill in the secrets it asks for (see `backend/.env.example`).
3. Set `FRONTEND_ORIGINS` to the web app's URL and `EXPO_PUBLIC_BACKEND_URL` (on `farmhand-web`) to the API URL. Both services redeploy.
4. Check `https://<api>/api/health` returns `{"ok": true}`.
5. Sign up in the web app with an email listed in `ADMIN_EMAILS`, then open `/api/admin/client-ip` with your token. `client_ip` must be your real public IP. If it shows a proxy address, set `CLIENT_IP_HEADER=true-client-ip` (or `cf-connecting-ip` behind Cloudflare) and check again.
6. If the old Emergent database has users, point `MONGO_URL` at it (or restore it into Atlas) and run once: `python scripts/migrate_images.py` (dry run), then `--apply`.

## 3. Build the mobile apps

```bash
cd frontend
npm i -g eas-cli && eas login
eas init                     # links the project, writes the projectId into app.json
eas env:create --environment production --name EXPO_PUBLIC_BACKEND_URL --value https://<api>
eas env:create --environment production --name EXPO_PUBLIC_GOOGLE_ANDROID_CLIENT_ID --value <id>
eas env:create --environment production --name EXPO_PUBLIC_GOOGLE_IOS_CLIENT_ID --value <id>
eas env:create --environment production --name EXPO_PUBLIC_GOOGLE_WEB_CLIENT_ID --value <id>
eas build --platform android --profile preview      # APK to test on phones
eas build --platform android --profile production   # AAB for Play
eas submit --platform android                       # uploads to the Play internal track
```

iOS: same with `--platform ios` after joining the Apple Developer Program.

## 4. Store listing checklist

- Privacy Policy URL: `https://<web app>/legal/privacy`. Fill in the `[placeholders]` in `frontend/src/legal/content.ts` first, and have it reviewed.
- Account deletion: in the app under Settings → Account & privacy → Delete account. Play also asks for a web link; the web app has the same screen after signing in.
- Google Play Data safety: collects name, email, photos, user-generated content, app interactions. Encrypted in transit, deletion available, not sold or shared for ads.
- Apple: user-generated content is covered by report + block + Terms (zero tolerance) + moderation. Review reports at `/api/admin/reports` within 24 hours.
- Screenshots: phone screenshots of Dashboard, Farm, AI assistant (with a plant photo), Community.

## 5. Feature flags

| Variable | Default | Turn on when |
| --- | --- | --- |
| `MARKETPLACE_ENABLED` | false | real listings and payments exist (FR-21) |
| `EMERGENT_AUTH_ENABLED` | false | never, unless old app builds must keep working during migration |
