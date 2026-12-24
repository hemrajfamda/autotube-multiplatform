---
title: Privacy Policy — AutoTube Multiplatform
---

# Privacy Policy — AutoTube Multiplatform

**Last Updated:** December 24, 2026

## 1. Overview
**AutoTube Multiplatform** is a personal content-publishing automation tool operated by `hemrajfamda`. It processes videos and metadata submitted by the owner via private Telegram groups to schedule and publish them to the owner's connected **YouTube**, **Facebook Page**, and **Instagram Business/Creator** accounts.

## 2. Information We Process
This app does **not** collect, track, profile, or sell personal information from the public. For automation purposes only, it processes:
- Video files, titles, descriptions, hashtags/tags, visibility settings, and scheduling preferences explicitly submitted by the owner through Telegram.
- Platform identifiers and access tokens (YouTube, Meta/Facebook Page, Instagram Business/Creator, and Telegram) stored securely in environment secrets solely to authenticate API requests.
- Upload queue metadata and status logs (such as job ID, status, timestamps, and published video URLs).

## 3. How Data Is Used
Data is used **strictly for automation** — specifically to:
- Extract, convert, and preview user-submitted videos.
- Match videos with their corresponding captions/metadata.
- Upload and schedule videos on the owner's connected YouTube, Facebook, and Instagram accounts.
- Send upload status notifications and reports back to the owner's Telegram group.

We do **not** sell, rent, trade, or share any data with third-party advertisers, data brokers, or analytics services.

## 4. Data Storage & Retention
- Downloaded and converted temporary video files are deleted from the automation runner immediately after processing/uploading completes.
- Access tokens and API credentials are stored in encrypted GitHub Actions Secrets and are never exposed publicly.
- Queue records (job IDs, titles, statuses, and published links) are stored only for tracking and preventing duplicate uploads.

## 5. Data Security
All API communications with Telegram, Google/YouTube, and Meta (Facebook & Instagram) occur over encrypted HTTPS connections. Access is restricted to the repository owner's authorized accounts and tokens.

## 6. Data Deletion & Revoking Access
You can revoke this app's access at any time directly from:
- **Facebook / Instagram:** Settings → Business Integrations / Apps and Websites
- **Google / YouTube:** Google Account → Security → Third-party apps & services

To request removal of any automation logs or queue metadata, please contact us using the email address below.

## 7. Contact
If you have any questions about this Privacy Policy or data handling practices, please contact:

- **App Name:** AutoTube Multiplatform
- **Email:** ghemraj118@gmail.com
- **Repository:** [https://github.com/hemrajfamda/autotube-multiplatform](https://github.com/hemrajfamda/autotube-multiplatform)
