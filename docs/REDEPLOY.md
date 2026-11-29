# Updating your live site (no coding needed)

Use these steps whenever new features are merged, for example business accounts or the expense tracker.
It takes about 10 minutes, most of it waiting. Your existing scans, receipts and closed months are kept.

## 1. Merge the change on GitHub

1. Open the pull request on GitHub.
2. Scroll down and click the green **Merge pull request** button, then **Confirm merge**.

## 2. Open AWS CloudShell

1. Sign in to the AWS console at https://console.aws.amazon.com.
2. In the top-right corner, check the region says **Ohio (us-east-2)**. If not, click it and pick Ohio.
   (Your site, https://13-59-114-219.sslip.io, lives there. If you deployed somewhere else, use that region instead in step 3.)
3. Click the **CloudShell** icon in the top bar (a small square with `>_` in it). A black terminal opens at
   the bottom of the page. The first time, it takes a minute to start.

## 3. Tell the site which email is the admin (one time)

Skip this if you already did it. Copy this line, change `YOUR@EMAIL.COM` to the email you'll log in with,
paste it into CloudShell and press Enter:

```bash
aws ssm put-parameter --region us-east-2 --name /ledger-checkup/ADMIN_EMAIL --type String --overwrite --value 'YOUR@EMAIL.COM'
```

It prints a small block with `"Version"` in it. That means it worked. The account with this email is the
**admin**; every other account is a regular user. (If you skip this, the first account created becomes the admin.)

## 4. Run the update

Copy this whole block, paste it into CloudShell, and press Enter:

```bash
if [ -d ledger-checkup ]; then cd ledger-checkup && git pull; else git clone https://github.com/Adagio02/ledger-checkup.git && cd ledger-checkup; fi
./deploy/aws/repair.sh us-east-2
```

It prints "Waiting for the server to finish..." and then nothing for 5 to 10 minutes. That is normal:
the server is downloading the new code and building it. Leave the tab open.

When it finishes, look for **SUCCESS: app is running** near the end. If you see **FAILED** instead,
copy everything it printed and send it to me.

## 5. Create your admin account (first time only)

Do this right after the update, before you share the site with anyone.

1. Open https://13-59-114-219.sslip.io. Your browser asks for a username and password one last time, like before.
   Type anything as the username and your **old shared password**.
2. You land on a **Create account** page with a note that says this is the first account. Enter your business
   name, **the same email you used in step 3**, and a new password. As admin, your password needs at least
   12 characters with a capital letter, a lowercase letter, a number and a symbol (for example `Ledger-Boss-2026!`,
   but pick your own). Click **Create account**.
3. You're taken straight to your dashboard, and every scan, receipt and closed month you had before is there.
   Your name in the top-right corner says **(admin)**. Only the admin account gets the old data.
4. From now on the browser popup is gone. You and every other business log in with email and password
   on the site's own login page. Each business only ever sees its own books.

Your name and email are in the top-right corner. Click it for **Account settings** (rename your business,
change your password, delete the account) and **Log out**.

## 6. Check it worked

1. Open https://13-59-114-219.sslip.io (refresh the page if it was already open). You see your dashboard, or the login page.
2. To see what a new customer sees, open a private/incognito window, go to the same address, click
   **Create account** and sign up with a different email. That account starts empty, has no **(admin)**
   label, and the sign-up form lists the regular-user password rules.
3. Open a scan. You should see three tabs: **Checkup**, **Expenses & receipts** and **Monthly cleanup**.

## Before you invite other businesses

If the site is still on a plain `http://` address, passwords and books travel unencrypted. Turn on the
padlock first: follow [HTTPS.md](HTTPS.md) (a free test address takes 10 minutes; your own domain is about
$11 a year). After that, use your `https://` address instead of the IP in step 6 above.

## Your admin page

Click your name in the top-right corner, then **Admin: all accounts**. Only you see this button. It shows
every business that signed up (name, email, date joined, number of scans) and the rules in force. Next to
each account:

- **Reset password** gives that person a new temporary password and logs them out. Send it to them and ask
  them to change it under **Account settings**.
- **Delete** permanently removes the account and all of its books (it asks you to confirm first).

You can't open other businesses' books from here; each business still only sees its own.

## Admin and password rules

These are the rules out of the box:

| Who | Password rule |
|---|---|
| You (admin) | At least 12 characters, with a capital letter, a lowercase letter, a number and a symbol |
| Everyone else | At least 10 characters, with at least one letter and one number |
| Everyone | Can't be a common password (like `password123`) or contain the name part of their email |

Logins use the person's email address as the username. By default anyone can sign up with any email.

To change a rule, run a line like the ones below in CloudShell, then run step 4 again (the update) so the
site picks it up. Change only the value at the end.

```bash
# Regular users: minimum length (any number from 8 to 64)
aws ssm put-parameter --region us-east-2 --name /ledger-checkup/USER_PASSWORD_MIN_LENGTH --type String --overwrite --value '10'
# Regular users: what the password must include. Pick from: upper, lower, letter, number, symbol (or none)
aws ssm put-parameter --region us-east-2 --name /ledger-checkup/USER_PASSWORD_NEEDS --type String --overwrite --value 'letter,number'
# You (admin): the same two settings
aws ssm put-parameter --region us-east-2 --name /ledger-checkup/ADMIN_PASSWORD_MIN_LENGTH --type String --overwrite --value '12'
aws ssm put-parameter --region us-east-2 --name /ledger-checkup/ADMIN_PASSWORD_NEEDS --type String --overwrite --value 'upper,lower,number,symbol'
# Optional: only allow sign-ups from certain email endings (doesn't apply to you)
aws ssm put-parameter --region us-east-2 --name /ledger-checkup/USER_EMAIL_DOMAINS --type String --overwrite --value 'mybusiness.com'
```

New rules apply to new sign-ups and password changes. People who already have an account keep their
current password.

## If someone forgets their password

Use **Reset password** on your admin page (above). If you're locked out of the admin account yourself,
run this in CloudShell (put in your email and a temporary password that follows the admin rules), then log in
with it and change it under **Account settings**:

```bash
cd ledger-checkup
INSTANCE=$(aws cloudformation describe-stacks --region us-east-2 --stack-name ledger-checkup --query "Stacks[0].Outputs[?OutputKey=='InstanceId'].OutputValue" --output text)
aws ssm send-command --region us-east-2 --instance-ids "$INSTANCE" --document-name AWS-RunShellScript \
  --parameters 'commands=["cd /opt/ledger-checkup && docker compose exec -T app python -m app.reset_password YOUR@EMAIL.COM Temp-Password-2026!"]'
```

## Optional settings

These are stored in AWS Systems Manager > Parameter Store, the same place as your password and AI key,
under `/ledger-checkup/`. Run step 3 again after changing one.

| Name | What it does |
|---|---|
| `ALLOW_SIGNUP` | Set to `off` to stop new businesses from signing up. Existing accounts can still log in. |
| `ADMIN_EMAIL` | The admin's email (step 3). Changing it moves the admin role to that account. |
| `USER_PASSWORD_MIN_LENGTH`, `USER_PASSWORD_NEEDS`, `ADMIN_PASSWORD_MIN_LENGTH`, `ADMIN_PASSWORD_NEEDS`, `USER_EMAIL_DOMAINS` | Password and email rules, see "Admin and password rules" above. |
| `RECEIPT_AI` | Set to `off` to keep receipt photos on your server (they're read by the built-in text scanner instead of the AI). |
| `VISION_MODEL` | The AI model that reads photos. Leave it unset unless reading fails; Groq's current vision model list is at https://console.groq.com/docs/vision. |
