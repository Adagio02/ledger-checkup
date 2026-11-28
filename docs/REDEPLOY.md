# Updating your live site (no coding needed)

Use these steps whenever new features are merged, for example business accounts or the expense tracker.
It takes about 10 minutes, most of it waiting. Your existing scans, receipts and closed months are kept.

## 1. Merge the change on GitHub

1. Open the pull request on GitHub.
2. Scroll down and click the green **Merge pull request** button, then **Confirm merge**.

## 2. Open AWS CloudShell

1. Sign in to the AWS console at https://console.aws.amazon.com.
2. In the top-right corner, check the region says **Ohio (us-east-2)**. If not, click it and pick Ohio.
   (Your site, 3.138.200.47, lives there. If you deployed somewhere else, use that region instead in step 3.)
3. Click the **CloudShell** icon in the top bar (a small square with `>_` in it). A black terminal opens at
   the bottom of the page. The first time, it takes a minute to start.

## 3. Run the update

Copy this whole block, paste it into CloudShell, and press Enter:

```bash
if [ -d ledger-checkup ]; then cd ledger-checkup && git pull; else git clone https://github.com/Adagio02/ledger-checkup.git && cd ledger-checkup; fi
./deploy/aws/repair.sh us-east-2
```

It prints "Waiting for the server to finish..." and then nothing for 5 to 10 minutes. That is normal:
the server is downloading the new code and building it. Leave the tab open.

When it finishes, look for **SUCCESS: app is running** near the end. If you see **FAILED** instead,
copy everything it printed and send it to me.

## 4. Create your owner account (first time after the accounts update)

Do this right after the update, before you share the site with anyone.

1. Open http://3.138.200.47. Your browser asks for a username and password one last time, like before.
   Type anything as the username and your **old shared password**.
2. You land on a **Create account** page with a note that says this is the first account. Enter your business
   name, your email and a new password (at least 8 characters), then click **Create account**.
3. You're taken straight to your dashboard, and every scan, receipt and closed month you had before is there.
   This first account is the owner account and is the only one that gets the old data.
4. From now on the browser popup is gone. You and every other business log in with email and password
   on the site's own login page. Each business only ever sees its own books.

Your name and email are in the top-right corner. Click it for **Account settings** (rename your business,
change your password, delete the account) and **Log out**.

## 5. Check it worked

1. Open http://3.138.200.47 (refresh the page if it was already open). You see your dashboard, or the login page.
2. To see what a new customer sees, open a private/incognito window, go to the same address, click
   **Create account** and sign up with a different email. That account starts empty.
3. Open a scan. You should see three tabs: **Checkup**, **Expenses & receipts** and **Monthly cleanup**.

## Before you invite other businesses

The site is still on a plain `http://` address, so passwords and books travel unencrypted. Get a domain
(about $12 a year) and turn on the secure padlock before you invite customers; that is the next step.

## If someone forgets their password

There is no email reset yet. In CloudShell, run this (put in their email and a temporary password), then send
them the temporary password and ask them to change it under **Account settings**:

```bash
cd ledger-checkup
INSTANCE=$(aws cloudformation describe-stacks --region us-east-2 --stack-name ledger-checkup --query "Stacks[0].Outputs[?OutputKey=='InstanceId'].OutputValue" --output text)
aws ssm send-command --region us-east-2 --instance-ids "$INSTANCE" --document-name AWS-RunShellScript \
  --parameters 'commands=["cd /opt/ledger-checkup && docker compose exec -T app python -m app.reset_password THEIR@EMAIL.COM TempPassword123"]'
```

## Optional settings

These are stored in AWS Systems Manager > Parameter Store, the same place as your password and AI key,
under `/ledger-checkup/`. Run step 3 again after changing one.

| Name | What it does |
|---|---|
| `ALLOW_SIGNUP` | Set to `off` to stop new businesses from signing up. Existing accounts can still log in. |
| `RECEIPT_AI` | Set to `off` to keep receipt photos on your server (they're read by the built-in text scanner instead of the AI). |
| `VISION_MODEL` | The AI model that reads photos. Leave it unset unless reading fails; Groq's current vision model list is at https://console.groq.com/docs/vision. |
