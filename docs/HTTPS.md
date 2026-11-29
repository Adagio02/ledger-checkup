# Turning on the padlock (HTTPS)

**Current live address: https://13-59-114-219.sslip.io** (fixed IP 13.59.114.219, set up with Part 1 below).
The old `http://3.138.200.47` no longer works.

These steps put the site on a `https://` address with the browser padlock. The certificate is free (Let's Encrypt), renews on its
own, and anyone who types `http://` is sent to `https://` automatically. Login cookies are also marked
"secure", so the browser never sends them over plain HTTP.

There are two parts. Part 1 is free and takes about 10 minutes. Part 2 gives you a proper name like
`ledgercheckup.com` for customers and costs about $11 a year.

## Open AWS CloudShell (both parts start here)

1. Sign in at https://console.aws.amazon.com and check the region in the top-right says **Ohio (us-east-2)**.
2. Click the **CloudShell** icon in the top bar (a small square with `>_`). A terminal opens at the bottom.
3. Copy this, paste it into CloudShell and press Enter to get the latest version:

```bash
if [ -d ledger-checkup ]; then cd ledger-checkup && git pull; else git clone https://github.com/Adagio02/ledger-checkup.git && cd ledger-checkup; fi
```

## Part 1: free padlock right now (no domain needed)

Paste this and press Enter:

```bash
./deploy/aws/set-domain.sh us-east-2 free
```

What you'll see:

1. `Fixed IP address: x.x.x.x`. The server gets a permanent IP address so a domain can point at it.
   **Its address changes once, now**, so the old `http://` address stops working. This costs the same
   as the address it has today (the free tier covers one).
2. `Free test address: x-x-x-x.sslip.io`. This is a free name that always points at your IP.
3. "Waiting for the server to finish..." and then nothing for 5 to 10 minutes. That's normal.
4. Near the end, `PADLOCK READY: https://x-x-x-x.sslip.io`, and on the last line, `Your site: https://...`.

Open that address. You should see the padlock next to it, and the login page. Your account, scans and
receipts are all still there.

If it says `HTTPS NOT READY YET` instead, wait 5 minutes and run `./deploy/aws/repair.sh us-east-2`. The
free sslip.io name is shared by many people, so Let's Encrypt sometimes makes it wait. If it keeps failing,
go straight to Part 2.

## Part 2: your own domain (about $11 a year)

### Buy it at Porkbun

Porkbun is cheap, includes free privacy (your name and address are hidden from the public domain records),
and has a simple screen for the one setting you need.

1. Go to https://porkbun.com.
2. Type the name you want in the big search box (for example `ledgercheckup`) and press Enter.
3. Pick one ending in **.com** if you can. Click the **cart icon** next to it.
4. Click **Cart** at the top right, then **Continue to billing**. Create an account when it asks.
5. Leave **Auto renew** on so the name doesn't expire. You don't need any add-ons (no email, no hosting,
   no SSL; the padlock is already free).
6. Pay. You'll get an email asking you to confirm your email address: click the link in it.

### Point it at your server

1. In Porkbun, click **Account** (top right), then **Domain Management**.
2. Next to your domain, click **DNS** (hover over the domain row if you don't see it).
3. Under **Current Records** at the bottom, delete the ones Porkbun made for you: click the trash-can
   icon next to each record of type **ALIAS** and **CNAME**.
4. Back in CloudShell, paste this, changing `yourname.com` to the domain you bought:

```bash
./deploy/aws/set-domain.sh us-east-2 yourname.com
```

5. It prints a line like `Type: A  Host/Name: (leave empty)  Answer/Value: 18.x.x.x`. In Porkbun's
   **Add Record** form at the top of the DNS page: set **Type** to **A**, leave **Host** empty, paste that
   number into **Answer**, and click **Add**.
6. Leave CloudShell open. It checks every 30 seconds and continues on its own once your domain points at the
   server (usually 5 to 15 minutes), then restarts the site. At the end you see `Your site: https://yourname.com`.

Use `https://yourname.com` from now on and send that to the businesses you invite.

## Good to know

- **Renewals are automatic.** Caddy (the part of the server in front of the app) renews the certificate
  about a month before it expires. You don't need to do anything.
- **Normal updates are unchanged.** Keep using `git pull && ./deploy/aws/repair.sh us-east-2`. The domain is
  remembered.
- **Changing the domain later:** run `set-domain.sh` again with the new name.
- **Going back to plain HTTP** (for troubleshooting only): `./deploy/aws/set-domain.sh us-east-2 off`.
- **If you delete the whole stack someday**, also release the fixed IP: EC2 console, left menu
  **Elastic IPs**, select `ledger-checkup`, **Actions > Release Elastic IP addresses**. A fixed IP that
  isn't attached to a running server is billed.
