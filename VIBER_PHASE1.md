# CHUE POS — Viber Channel publishing (Phase 1)

This implementation uses the official Viber **Channels Post API**, not the separately billed one-to-one chatbot API. Customer chats are not read, and posting does not create orders, record sales, reserve stock, or deduct stock. No automatic post is sent on setup or on product changes.

## Setup (after reviewing and deploying the paired backend/frontend branches)

1. Only a Viber channel super admin can retrieve the Channel authentication token (Channel Info → Developer Tools). Treat it as a password. Do not paste it in chat, GitHub, the browser console, or the React app.
2. Set `VIBER_CHANNELS_JSON` in the **backend** Seenode environment. Use the exact PostgreSQL tenant schema and a public HTTPS **backend origin already assigned to that tenant in `customers.Domain`** (not the Vercel frontend, not an `/api/` URL). Example with placeholders:

   ```json
   {"storea":{"token":"REPLACE_WITH_REAL_CHANNEL_TOKEN","origin":"https://api-storea.chuefamily.online"}}
   ```

   Add another object key for another business only when ready; the code has no global fallback and rejects duplicate tokens across tenants. If the channel has multiple super admins, the deterministic first super admin ID is used by default. Set an optional `sender_id` in its config if you need a particular super admin; connection testing verifies that ID. The token, webhook key and sender ID stay on the server.
3. Apply migrations in a disposable development database first. Back up the production PostgreSQL database before the later production deployment. `python manage.py migrate_schemas --tenant` applies the new tenant-only tables. The existing build script also runs `migrate_schemas`. No pre-existing tables or records are altered by the new migration.
4. Ensure the backend can handle concurrent requests: Viber calls the webhook and may fetch the picture while the original POS request is waiting. For Gunicorn, add `--threads 4` (or multiple workers) to the existing startup command; a single synchronous worker can deadlock the registration or media fetch. Keep the existing correct bind/port and WSGI module.
5. Admin login → **Viber Publishing** → **Test connection**. Verify the returned channel name. **Register webhook** contacts Viber and replaces the webhook for this channel (it does not send a message). A valid, accessible HTTPS origin is required for Viber to call the webhook and fetch JPEG images. Registration should return success. If there is a pre-existing integration on the channel, do not replace its webhook without reviewing it.
6. Select a product, its in-stock variants and pairs per bundle. Upload JPEG/PNG/WebP (max 10 MB; converted to JPEG below 1 MB, metadata discarded). Generate the caption. Review or edit it, keeping the first line with the stable `P-<product id>` code. The preview uses the current wholesale unit price and active-location stock; mixed prices never generate a single estimated bundle price. A changed price, stock, SKU or attributes requires a fresh preview. Publish manually after confirming the destination. Product images are stored securely per tenant as part of a post, not as a general image gallery. Viber necessarily needs a public random-ID `.jpeg` URL for each intended advertising image; do not upload private/customer images. A public post image may be copied by recipients.
7. Check history and the actual channel. `SENT` means the provider accepted the request, not that all subscribers have seen it. No automatic retry is made after a lost response: `UNKNOWN` or lingering `PENDING` means verify the channel before making another post. Request UUIDs prevent retransmitting an identical saved request.

## Testing

With project dependencies installed:

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test viber_integration.tests.test_core
# Use only the local disposable PostgreSQL test database:
python manage.py test viber_integration.tests.test_integration
```

The integration test uses dummy tokens and mocked provider calls. No real message is published. Test UI on desktop + iPad and use a test channel for the first live integration check; do not commit credentials. For actual deployment use the matching frontend feature branch, then verify existing catalog, checkout and cross-tenant behavior.

Official API reference: https://developers.viber.com/docs/tools/channels-post-api/
