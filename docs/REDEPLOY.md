# Updating your live site (no coding needed)

Use these steps whenever new features are merged, for example the expense tracker and monthly cleanup.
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

## 4. Check it worked

1. Open http://3.138.200.47 (refresh the page if it was already open).
2. Open a scan. You should now see three tabs: **Checkup**, **Expenses & receipts** and **Monthly cleanup**.
3. On **Expenses & receipts**, click **Add receipt photos** and pick a photo of a receipt. A few seconds later
   it shows up with the vendor, date and total filled in. Click **Check details** to confirm or correct them.

## Optional settings

These are stored in AWS Systems Manager > Parameter Store, the same place as your password and AI key,
under `/ledger-checkup/`. Run step 3 again after changing one.

| Name | What it does |
|---|---|
| `RECEIPT_AI` | Set to `off` to keep receipt photos on your server (they're read by the built-in text scanner instead of the AI). |
| `VISION_MODEL` | The AI model that reads photos. Leave it unset unless reading fails; Groq's current vision model list is at https://console.groq.com/docs/vision. |
