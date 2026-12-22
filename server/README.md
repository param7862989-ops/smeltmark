# Smeltmark on a server

One Linux server runs everything in Docker: Caddy (HTTPS), the website, the worker, Postgres and Redis.
Only Caddy can be reached from outside. The steps below are for Oracle Cloud's Always Free server, but only
steps 1 to 3 are about Oracle.

**Try it on a laptop first.** This needs Docker, takes about a minute, and cleans up after itself:

```bash
server/try.sh
```

## 1. The server

1. Sign up at Oracle Cloud. Choose **India West (Mumbai)** or **India South (Hyderabad)** as the home region.
   Free servers only work there, and it can't be changed.
2. Make a compute instance: Ubuntu, shape `VM.Standard.A1.Flex`, 1 OCPU and 6 GB of memory. Check that it says
   "Always Free". If it says "out of host capacity", try again later. Save the SSH key.
3. Give it a reserved public IP address, so the address never changes.
4. In the network's security list, add ingress rules for TCP ports 80 and 443 from `0.0.0.0/0`. If the site still
   can't be reached later, look at `/etc/iptables/rules.v4` on the server. Oracle warns against using UFW.

Oracle may take back a server that looks idle for 7 days: processor, network and memory all under 20%.

## 2. The web address and email

1. Point the domain, such as `app.example.com`, to the server's IP address with an A record.
2. Set up email. In Oracle's Email Delivery: add the domain with its SPF and DKIM records, add the approved
   sender, and make SMTP credentials. The console shows the host. Use port **465**. Amazon SES works as well,
   on port 587 (`../README.md`).

## 3. A place for backups

Make a **private** bucket in Object Storage and a Customer Secret Key, which is shown only once. The free 20 GB
includes the backups. A backup kept only on the server is lost with it.

## 4. Install

Log in to the server with SSH, install Docker by its own instructions for Ubuntu, and copy the code there with
`git clone`. For a private repository, add a read-only deploy key in GitHub first. Then, in `smeltmark/server`:

```bash
./make-env.sh app.example.com
nano .env
docker compose run --rm copy config
```

- `.env` holds every secret. Fill in email and the privacy contact. **Keep a copy in a password manager.**
  Backups don't include it, and without its secret key every login and share link ends.
- The last command sets up the bucket. Name it `backups`, type `s3`, provider `Other`, with the secret key. The
  endpoint is `https://<namespace>.compat.objectstorage.<region>.oci.customer-oci.com`. Then set
  `BACKUP_TO=backups:<bucket name>` in `.env`.

Start it, and make the first admin:

```bash
docker compose up -d --build --wait
docker compose exec web python manage.py createsuperuser
docker compose exec web python manage.py sendtestemail you@example.com
```

If it doesn't start, `docker compose logs setup` says which setting is missing. The admin at `/admin/` has no
password page: log in with a code by email first. The password that `createsuperuser` asks for is never used.

## 5. Backups every day

Run one by hand, then add it to `crontab -e`, here at 2:00 in India (the server's clock is in UTC):

```bash
./backup.sh
```

```
30 20 * * * /home/ubuntu/smeltmark/server/backup.sh >> /home/ubuntu/backup.log 2>&1
```

Database copies are kept for 14 days. Uploaded files are copied once and never removed from the bucket.
Nobody is told when a backup fails, unless `BACKUP_PING_URL` is the address of a service that notices when the
daily call doesn't come.

**Try a restore before the first customer**, on a second server or on a laptop, and again every few months. On a
new server with the old `.env`, before anything else is started:

```bash
./restore.sh
docker compose up -d --build --wait
```

It takes the newest backup, or the one you name, and refuses if the database isn't empty. Then remove again, with
`manage.py anonymise`, anyone who was removed after that backup was made.

## 6. Before the first plant uses it

- [ ] `docker compose exec web python manage.py check --deploy` finds nothing.
- [ ] A login code arrives, a bill is read, and a report downloads.
- [ ] A share link opens on a phone that isn't on your network.
- [ ] A backup from the bucket was restored somewhere else, and the bills in it open.
- [ ] An uptime checker looks at `/health/`, and `SENTRY_DSN` is set.
- [ ] The privacy page names the hosting company and says that backups are kept for 14 days.
- [ ] After a week, `SECURE_HSTS_SECONDS` in `config/settings.py` is raised to a year.

## Updating

```bash
./backup.sh
git pull
docker compose up -d --build --wait
```

The site is down for some seconds. Update Ubuntu as well (`sudo apt update && sudo apt upgrade`), and fetch newer
versions of Caddy, Postgres and Redis every month or so with `docker compose pull --ignore-buildable`.
