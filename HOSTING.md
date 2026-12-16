# Hosting on Hostinger

This puts the app online at your own HTTPS address, protected by a password. You need a Hostinger **VPS**
plan; their regular web hosting plans can't run Python apps. The smallest VPS (KVM 1) is enough.

What you'll end up with: the app and Caddy (which gets a free HTTPS certificate automatically) running in
Docker. Your projects, settings and connected accounts are kept on a Docker volume and survive restarts and
updates. The simulation and scheduled posts keep running when your browser is closed.

## 1. Set up the VPS

1. Buy a VPS plan in Hostinger.
2. When asked for an operating system, choose the **Docker** template (Ubuntu 24.04 with Docker and Docker
   Compose already installed). Set a strong **root password** and keep it safe.
3. In hPanel go to **VPS → Manage → Overview** and note two things:
   - the **IP address** (e.g. `123.45.67.89`)
   - the **hostname** (e.g. `srv123456.hstgr.cloud`)

   You can use the hostname as your web address. To use your own domain instead (e.g. `agency.example.com`),
   add a DNS **A record** for it pointing to the VPS IP address, and wait until it works.
4. If you turned on Hostinger's VPS firewall, allow ports **22** (SSH), **80** and **443**.

## 2. Upload the project

On **your own computer**, open a terminal in the folder that contains `agency-sim.zip`. On Windows that's
PowerShell; on a Mac it's Terminal. Then run this, with your VPS IP address in place of `123.45.67.89`:

```bash
scp agency-sim.zip root@123.45.67.89:/root/
```

Type `yes` if it asks whether to continue, then enter the root password. (Nothing shows while you type the
password; that's normal.)

## 3. Connect to the VPS

Either use **Browser terminal** in hPanel (VPS → Manage), or run this on your computer:

```bash
ssh root@123.45.67.89
```

All the remaining commands run **on the VPS**.

## 4. Unpack it

```bash
apt-get update && apt-get install -y unzip
```
```bash
unzip agency-sim.zip && cd agency-sim
```

## 5. Add your settings

```bash
cp .env.example .env
```
```bash
nano .env
```

Fill in the three lines:

- `ANTHROPIC_API_KEY=` your key from console.anthropic.com (or leave it empty to try dry-run mode first)
- `AGENCY_PASSWORD=` the password you'll use to sign in. Make it long (at least 10 characters) and unique.
- `DOMAIN=` your hostname or domain from step 1, without `https://` (e.g. `srv123456.hstgr.cloud`)

Save and exit: press **Ctrl+O**, **Enter**, then **Ctrl+X**.

## 6. Start it

```bash
docker compose up -d --build
```

The first build takes a few minutes. Then open `https://your-domain` in your browser (e.g.
`https://srv123456.hstgr.cloud`) and sign in with your password. The HTTPS certificate is issued
automatically on the first visit. If the browser shows a security warning, wait a minute and reload.

If you set an API key, go to **Settings** and untick **Dry run** to get real results.

## Alternative: Hostinger Docker Manager, straight from GitHub

No upload and no terminal needed. In hPanel, open your VPS → **Docker Manager** → **Compose**,
paste the contents of [`deploy/hostinger-compose.yml`](deploy/hostinger-compose.yml), and set these
environment variables:

| Variable | Value |
| --- | --- |
| `AGENCY_PASSWORD` | your sign-in password, 10+ characters |
| `DOMAIN` | your VPS hostname, e.g. `srv123456.hstgr.cloud` |
| `APP_REPO` | this repository, e.g. `owner/agency-sim` |
| `ANTHROPIC_API_KEY` | your Claude API key (leave out for dry-run mode) |
| `GITHUB_TOKEN` | only if the repository is private: a read-only token for it |

The app downloads the code from GitHub every time it starts, so **restarting the project in
Docker Manager installs the latest version**. Your data stays in the `agency-data` volume.

## Everyday commands (run in the `agency-sim` folder on the VPS)

| What | Command |
|---|---|
| See what the app is doing | `docker compose logs -f app` (Ctrl+C to stop watching) |
| Stop it | `docker compose down` (your data is kept) |
| Start it again | `docker compose up -d` |
| Change the password or API key | `nano .env`, then `docker compose up -d` |

### Updating to a new version

Upload the new `agency-sim.zip` as in step 2, then on the VPS:

```bash
cd /root && unzip -o agency-sim.zip && cd agency-sim && docker compose up -d --build
```

Your `.env` file and your data are kept.

### Backing up your data

```bash
docker run --rm -v agency-sim_agency-data:/d -v "$PWD":/b alpine tar czf /b/agency-backup.tgz -C /d .
```

This writes `agency-backup.tgz` in the current folder. Download it to your computer with
`scp root@123.45.67.89:/root/agency-sim/agency-backup.tgz .` (run that on your computer).

## Security notes

- Everything (the app and its API) requires your password. The app refuses to start online without one.
  After 10 wrong attempts from the same address, sign-in is blocked for 15 minutes.
- Your API key and password are only in `.env` on the server. Social media credentials are stored on the
  data volume with owner-only permissions. Don't share `.env` or your backups.
- Changing `AGENCY_PASSWORD` signs out every browser.
- Anyone with your password can approve posts to your accounts, so keep it to yourself.
