# Santa Circle (Secret Santa, gift budget Rs 200)

A simple Secret Santa web app built with Flask. Uses **SQLite** locally and **PostgreSQL** automatically when `DATABASE_URL` or `POSTGRES_URL` is configured (ideal for **Vercel**).

## Run on your computer (Python 3.9+)
    pip install -r requirements.txt
    python app.py
Open http://localhost:5000

Friends on the same Wi-Fi can use http://YOUR-LAPTOP-IP:5000 while it runs.
Open the site with that address before copying the invite link.
(A college network or firewall may block this.)

## Deploy on Vercel (so friends can use it from anywhere)
Vercel's serverless filesystem is temporary, so this app uses PostgreSQL on Vercel instead of a local `santa.db` file.

1. Push this repo to GitHub.
2. Go to https://vercel.com/new and import your GitHub repository.
3. Click **Deploy** (Vercel detects `vercel.json` and `api/index.py` automatically).
4. In your Vercel project, open **Storage** -> connect a free **Neon Postgres** (or **Supabase**) database. This adds `DATABASE_URL` / `POSTGRES_URL` automatically.
5. (Recommended) In **Settings -> Environment Variables**, add:
   - `SECRET_KEY` — any long random string (for session cookies)
   - `BUDGET` — optional gift budget in INR (default `200`)
6. Click **Redeploy** and verify `/health` returns `{"database":"postgres","status":"ok"}`.
7. Share the Vercel URL with your friends!

## How to play
1. Organiser creates a group (name + PIN) and shares the invite link.
2. Friends join with their name and own PIN, and can add a wishlist.
3. Organiser taps "Draw secret names" (3 or more people).
4. Each person logs in and opens their gift box.

## Good to know
- Nobody gets themself and nobody is picked twice.
- Friends and the organiser cannot see others' matches on the site.
- There is no PIN reset, so remember your PIN.
- Set the `BUDGET` environment variable (or change default in `app.py`) for a different amount.
