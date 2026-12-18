# CheckVDOSP

Web application for searching and downloading watermark-free videos from **Douyin** and **Bilibili**, with integrated **Shopee** product link lookup.

## Features

- **Multilingual Video Search:** Search using Thai or English keywords; automatically translates queries and fetches matching clips from Douyin and Bilibili.
- **Shopee Product Lookup:** Paste full Shopee URLs, `/product/...` links, or short `s.shopee.co.th` links to extract product metadata and discover related videos.
- **Preview & Download:** Stream video previews in the browser and download watermark-free MP4 files or MP3 audio tracks.

## Tech Stack

- **Backend:** Python 3 (`main.py`, `services/`)
- **Frontend:** HTML, CSS, JavaScript (`static/`)

## Getting Started

1. Install Python dependencies:

```bash
pip install -r requirements.txt
```

2. Configure `config.json` as needed and start the server:

```bash
python main.py
```
