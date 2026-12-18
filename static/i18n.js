(() => {
  const STORAGE_KEY = 'checkvdosp_ui_lang';

  const DICT = {
    'ค้นหาโหลดคลิปไร้ลายน้ำ & สตูดิโอตัดต่อทำคลิปรีวิว AI': 'Watermark-Free Video Downloader & AI Review Studio',
    '🔍 หน้าที่ 1: ค้นหาและโหลดคลิป': '🔍 Page 1: Search & Download',
    '🎬 หน้าที่ 2: สตูดิโอตัดต่อ AI': '🎬 Page 2: AI Video Studio',
    '🔑 API Google AI': '🔑 Google AI API',
    'ค้นหาวิดีโอ': 'Search Videos',
    'คำค้นยอดฮิต:': 'Trending:',
    '🐱 แมว (Cat)': '🐱 Cat',
    '🍜 อาหาร (Food)': '🍜 Food',
    '💃 เต้น (Dance)': '💃 Dance',
    '😂 ตลก (Funny)': '😂 Funny',
    '🍳 หม้อทอดไร้น้ำมัน': '🍳 Air Fryer',
    'โหมดที่ 2': 'Mode 2',
    'วางลิงก์สินค้า Shopee ค้นหาวิดีโอ': 'Paste Shopee Product Link to Find Videos',
    'รายละเอียดสินค้าจาก Shopee': 'Shopee Product Details',
    'ปิด ✕': 'Close ✕',
    'ทั้งหมด (All)': 'All Sources',
    'มาจาก: Douyin (抖音)': 'From: Douyin (抖音)',
    'มาจาก: Bilibili (哔哩哔哩)': 'From: Bilibili (哔哩哔哩)',
    'กำลังค้นหาวิดีโอจาก Douyin และ Bilibili...': 'Searching Douyin and Bilibili...',
    'ระบบกำลังดึงข้อมูลปกคลิปและลิงก์ดาวน์โหลดแบบไม่มีลายน้ำ': 'Fetching thumbnails and watermark-free download links',
    'พร้อมค้นหาและดาวน์โหลดวิดีโอ': 'Ready to search and download videos',
    '⬇ โหลดวิดีโอเพิ่ม (+100 คลิป)': '⬇ Load More (+100 Clips)',
    'STUDIO AI • หน้าที่ 2': 'STUDIO AI • PAGE 2',
    '🎬 สตูดิโอทำคลิปรีวิวสินค้า AI (ตัดยำสลับฉาก + พากย์เสียง + ซับไตเติ้ล)': '🎬 AI Product Review Video Studio (Auto-Cut + Voiceover + Subtitles)',
    '🔍 + เลือกคลิปเพิ่มจากหน้าค้นหา': '🔍 + Add Clips from Search',
    '🔑 จัดเก็บ API Google AI': '🔑 Manage Google AI Keys',
    'คลิปวิดีโอต้นฉบับ & ระบบตัดยำสลับฉากแบบสุ่ม': 'Source Clips & Random Cut Sequencer',
    'ส่งมาจากหน้าหาคลิป หรือ อัปโหลดจากเครื่อง PC (ระบบปิดเสียงต้นฉบับให้อัตโนมัติ)': 'Sent from Search or uploaded from PC (original audio is muted automatically)',
    '💻 อัปโหลดคลิปจากเครื่อง PC': '💻 Upload Clips from PC',
    'เลือกได้หลายไฟล์ (.MP4, .MOV, .WEBM)': 'Multiple files supported (.MP4, .MOV, .WEBM)',
    '🔍 เลือกส่งคลิปจากหน้าค้นหา (หน้าที่ 1)': '🔍 Send Clips from Search (Page 1)',
    'ล้างคิวคลิปทั้งหมด': 'Clear All Clips',
    'ความยาวต่อจังหวะตัดหั่น (Cut Pace):': 'Cut Pace Duration:',
    '⚡ เร็วมาก (ตัดสลับทุก ~1.5 วินาที)': '⚡ Ultra Fast (~1.5s per cut)',
    '🔥 กระชับหยุดนิ้ว (ตัดสลับทุก ~2.0 วินาที • แนะนำ)': '🔥 Snappy Hook (~2.0s per cut · Recommended)',
    '🎬 สมดุลกำลังดี (ตัดสลับทุก ~2.8 วินาที)': '🎬 Balanced (~2.8s per cut)',
    '✨ เน้นโชว์รายละเอียดสินค้า (~3.5 วินาที)': '✨ Product Detail Focus (~3.5s per cut)',
    'เอฟเฟกต์รอยต่อฉาก (Transition):': 'Scene Transition:',
    '🎲 สุ่มเอฟเฟกต์อัตโนมัติทุกฉาก': '🎲 Randomize Every Cut',
    '🔍 Cross Zoom (ซูมซ้อนนุ่มนวล)': '🔍 Cross Zoom (Smooth)',
    '💨 Whip Slide (ปัดสไลด์เร็ว)': '💨 Whip Slide (Fast)',
    '⚡ Flash Pop (แฟลชเด้งป๊อป)': '⚡ Flash Pop',
    '✂️ Hard Cut (ตัดฉับไวไร้เอฟเฟกต์)': '✂️ Hard Cut',
    '🔀 สุ่มสลับตำแหน่งคลิปใหม่': '🔀 Shuffle Clip Order',
    'ลิงก์สินค้า Shopee & ให้ Google AI คิดบท + พากย์เสียง + ซับไตเติ้ล': 'Shopee Product Link & Google AI Script + Voice + Subtitles',
    'หากค้นหาด้วยลิงก์ Shopee ในหน้า 1 ไว้แล้ว ระบบจะดึงข้อมูลมาให้อัตโนมัติ หรือวางลิงก์ใหม่ด้านล่างได้เลย': 'Auto-synced if searched on Page 1, or paste a new Shopee link below.',
    '✓ ซิงค์จากหน้า 1 แล้ว': '✓ Synced from Page 1',
    '📥 ดึงชื่อ & รายละเอียดสินค้า': '📥 Fetch Product Title & Details',
    'ชื่อสินค้า (ส่งให้ Google AI):': 'Product Name (for Google AI):',
    'รายละเอียดสินค้า / จุดเด่น (ส่งให้ Google AI คิดบทขายของ):': 'Product Details / Highlights (for AI Script):',
    'ความยาวคลิปเป้าหมาย:': 'Target Clip Duration:',
    '15 วินาที (สั้นกระชับ)': '15s (Short)',
    '20 วินาที (กำลังฮิต TikTok)': '20s (TikTok Sweet Spot)',
    '30 วินาที (รีวิวครบถ้วน)': '30s (Full Review)',
    '45 วินาที (เจาะลึกละเอียด)': '45s (In-Depth)',
    '60 วินาที (1 นาทีเต็ม)': '60s (1 Minute)',
    'สไตล์บทพากย์ AI:': 'AI Narration Style:',
    '🎙️ Podcast + อารมณ์โฆษณา (แนะนำ • พูดเร็ว ชวนคุยป้ายยา)': '🎙️ Podcast + Promo (Recommended)',
    '🔥 ป้ายยาขายของหยุดนิ้ว': '🔥 High-Converting Hook',
    '⭐ รีวิวใช้จริงป้ายยาเพื่อน': '⭐ Honest Friend Review',
    '⚡ สรุปจุดเด่นสเปกครบ': '⚡ Key Specs Summary',
    '🛒 โปรเดือดของมันต้องมี': '🛒 Flash Deal Must-Have',
    'เสียงพากย์ Google AI (Voiceover):': 'Google AI Voiceover:',
    '✨ Puck (Google AI • ชาย • สดใส มีพลัง • แนะนำ)': '✨ Puck (Male · Energetic · Recommended)',
    '✨ Aoede (Google AI • หญิง • สดใส มีเสน่ห์)': '✨ Aoede (Female · Bright)',
    '✨ Kore (Google AI • หญิง • นุ่มนวล ชัดเจน)': '✨ Kore (Female · Clear)',
    '⚡ Fenrir (Google AI • ชาย • หนักแน่น ทรงพลัง)': '⚡ Fenrir (Male · Bold)',
    '☕ Charon (Google AI • ชาย • ทุ้มลึก สุขุม)': '☕ Charon (Male · Deep)',
    'ความเร็วเสียงพากย์:': 'Voiceover Speed:',
    '1.0x ปกติ': '1.0x Normal',
    '1.15x กระฉับกระเฉง (แนะนำ)': '1.15x Crisp (Recommended)',
    '1.25x เร็วสไตล์ TikTok': '1.25x Fast (TikTok Style)',
    '✨ ให้ AI คิดบท + สร้าง Header + พากย์เสียง + ทำซับไตเติ้ล': '✨ Generate AI Script + Header + Voice + Subtitles',
    'เลือก Template & ปรับแต่ง Header (ตัวใหญ่ มีสโตรก ไร้พื้นหลัง) + ซับไตเติ้ล': 'Select Template & Customize Header + Subtitles',
    'ปรับแต่งปุ๊บ เห็นผลบนจอ Preview Video ด้านขวาแบบเรียลไทม์ทันที': 'Changes update the live video preview on the right in real time.',
    '🎨 เลือกสไตล์ Template (มี Header + เสียงพากย์ + Subtitle ในตัว):': '🎨 Template Style (Header + Voiceover + Subtitles):',
    'HEADER พาดหัวด้านบน': 'TOP VIDEO HEADER',
    'ตัวใหญ่เด่นชัด • ใส่เส้นขอบ Stroke • ไม่มีพื้นสี่เหลี่ยมด้านหลัง': 'Bold headline with clean stroke and transparent background',
    'ข้อความ Header บนคลิป (AI คิดให้ หรือพิมพ์ปรับเองได้เลย):': 'Header Text on Video:',
    'สีตัวอักษร Header:': 'Header Text Color:',
    'สีเส้นขอบ (Stroke):': 'Stroke Color:',
    '💬 บทพากย์ & ซับไตเติ้ล (แก้ไขคำพูดแล้วกดพากย์เสียงใหม่ได้):': '💬 Script & Subtitles (Editable):',
    '🔄 พากย์เสียง & ซิงค์ซับไตเติ้ลตามบทที่แก้': '🔄 Re-Synthesize Voice & Sync Subtitles',
    'แสดงแถบพื้นหลังซับไตเติ้ล': 'Show Subtitle Background Bar',
    '▶ Preview Video (พรีวิวคลิปเรียลไทม์)': '▶ Live Video Preview',
    '▶ เล่นพรีวิว': '▶ Play Preview',
    '↺ เริ่มใหม่': '↺ Restart',
    '🔊 เสียงพากย์': '🔊 Voiceover Audio',
    'ลำดับฉากที่สุ่มตัดยำ (Random Cut Timeline):': 'Random Cut Scene Timeline:',
    '0 ฉาก': '0 scenes',
    '💾 เรนเดอร์และสร้างไฟล์วิดีโอ (.MP4)': '💾 Render & Export (.MP4)',
    'กำลังเรนเดอร์วิดีโอ...': 'Rendering video...',
    '🎬 พรีวิวไฟล์วิดีโอ .MP4 ที่เรนเดอร์เสร็จแล้ว': '🎬 Rendered .MP4 Preview',
    '⬇ ดาวน์โหลดคลิป .MP4 ลงเครื่อง': '⬇ Download .MP4',
    'หน้าจัดเก็บ API Google AI (Gemini API Key)': 'Google AI (Gemini) API Key Manager',
    'ใช้สำหรับให้ AI คิดบทขายของ, สร้าง Header และพากย์เสียง Google AI': 'Used for AI scriptwriting, headline generation, and Google AI voiceovers.',
    'รายการ Google Gemini API Key (ใส่หลายคีย์ได้ บรรทัดละ 1 คีย์):': 'Gemini API Keys (one per line for rotation):',
    'รับ API Key ฟรีที่ Google AI Studio ↗': 'Get Free API Key at Google AI Studio ↗',
    '⚡ ทดสอบ API Key': '⚡ Test API Key',
    '💾 บันทึก API Key': '💾 Save API Key',
    'เปิดลิงก์ต้นฉบับ ↗': 'Open Source Link ↗',
    '🎬 ส่งไปทำคลิป (หน้า 2)': '🎬 Send to Studio (Page 2)',
    '⬇ โหลดวิดีโอ (.MP4 ไร้ลายน้ำ)': '⬇ Download Video (.MP4)',
    '🎵 โหลดเฉพาะเสียง (.MP3)': '🎵 Download Audio (.MP3)',
    '🎬 หน้าที่ 2: ทำคลิป AI': '🎬 Page 2: AI Video Studio',
    '0 คลิป': '0 clips',
    '🔑 ตั้งค่า API Google AI': '🔑 Google AI API Settings',
    'โหมดที่ 1': 'Mode 1',
    'ค้นหาวิดีโอจากคำค้นหา (Douyin & Bilibili)': 'Search Videos by Keyword (Douyin & Bilibili)',
    'และ': 'and',
    '"🎬 ส่งไปทำคลิป"': '"🎬 Send to Studio"',
    'กดปุ่ม "🎬 ส่งไปทำคลิป" บนการ์ดวิดีโอ': 'Click "🎬 Send to Studio" on a video card',
    'รายการคลิปที่จะนำมาตัดยำรวมกัน (': 'Clips queued for remixing (',
    'คลิป):': 'clips):',
    'ขนาด Header (': 'Header Size (',
    'ความหนาขอบ Stroke (': 'Stroke Width (',
    'ขนาดซับไตเติ้ล (': 'Subtitle Size (',
    'ความหนาขอบซับ (': 'Subtitle Stroke (',
    'ผู้โพสต์:': 'Creator:',
  };

  const PLACEHOLDER_DICT = {
    'พิมพ์คำค้นหา 1 หรือหลายคำก็ได้ (เช่น สายชาร์จ ขาตั้งกล้อง, แมว, air fryer)...': 'Enter one or more keywords (e.g., phone tripod, cat, air fryer)...',
    'วางลิงก์ Shopee เช่น https://shopee.co.th/... หรือ https://s.shopee.co.th/...': 'Paste Shopee URL e.g. https://shopee.co.th/... or https://s.shopee.co.th/...',
    'วางลิงก์สินค้า Shopee (https://s.shopee.co.th/... หรือ https://shopee.co.th/product/...)': 'Paste Shopee product URL...',
    'เช่น DJI Osmo Mobile 8P ไม้กันสั่นมือถืออัจฉริยะ มีไฟเสริมและรีโมท...': 'e.g. DJI Osmo Mobile Gimbal Stabilizer...',
    'วางรายละเอียดสินค้า สเปก หรือจุดเด่นที่ต้องการให้ AI นำไปเขียนบทพากย์ป้ายยา...': 'Paste product specs or key selling points for AI narration...',
    'พิมพ์พาดหัวตัวใหญ่เด่นๆ บนคลิป...': 'Enter bold headline text for the clip...',
    'บทพากย์ที่ AI เขียนให้จะแสดงที่นี่ สามารถพิมพ์แก้ไขเองได้ตามต้องการ...': 'AI-generated script appears here (editable)...',
    'AIzaSy... (วางได้หลายคีย์ บรรทัดละ 1 คีย์ ระบบจะสลับคีย์อัตโนมัติ)': 'AIzaSy... (paste one key per line for auto-rotation)',
  };

  const origText = new WeakMap();
  const origPh = new WeakMap();
  let lang = localStorage.getItem(STORAGE_KEY) === 'th' ? 'th' : 'en';
  let applying = false;

  function translateTree(root) {
    applying = true;
    try {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      let node;
      while ((node = walker.nextNode())) {
        const tag = node.parentElement?.tagName;
        if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'TEXTAREA') continue;
        if (!origText.has(node)) origText.set(node, node.nodeValue);
        const raw = origText.get(node);
        const trimmed = raw.trim();
        if (!trimmed) continue;
        if (lang === 'en' && DICT[trimmed]) {
          node.nodeValue = raw.replace(trimmed, DICT[trimmed]);
        } else if (lang === 'th') {
          node.nodeValue = raw;
        }
      }
      root.querySelectorAll('input[placeholder], textarea[placeholder]').forEach((el) => {
        if (!origPh.has(el)) origPh.set(el, el.getAttribute('placeholder') || '');
        const rawPh = origPh.get(el);
        el.setAttribute('placeholder', lang === 'en' && PLACEHOLDER_DICT[rawPh] ? PLACEHOLDER_DICT[rawPh] : rawPh);
      });
    } finally {
      applying = false;
    }
  }

  function applyLang(next) {
    lang = next === 'th' ? 'th' : 'en';
    localStorage.setItem(STORAGE_KEY, lang);
    document.documentElement.lang = lang;
    translateTree(document.body);
    const th = document.getElementById('cv-lang-th');
    const en = document.getElementById('cv-lang-en');
    if (th && en) {
      th.className = lang === 'th' ? 'px-2.5 py-1 rounded-lg text-xs font-bold bg-rose-500 text-white' : 'px-2.5 py-1 rounded-lg text-xs font-bold text-slate-400 hover:text-white';
      en.className = lang === 'en' ? 'px-2.5 py-1 rounded-lg text-xs font-bold bg-rose-500 text-white' : 'px-2.5 py-1 rounded-lg text-xs font-bold text-slate-400 hover:text-white';
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    const navWrap = document.getElementById('navPage1Btn')?.parentElement?.parentElement;
    if (navWrap && !document.getElementById('cv-lang-toggle')) {
      const toggle = document.createElement('div');
      toggle.id = 'cv-lang-toggle';
      toggle.className = 'inline-flex p-1 rounded-xl bg-slate-900 border border-slate-800 gap-1';
      toggle.innerHTML =
        '<button type="button" id="cv-lang-th">TH</button>' +
        '<button type="button" id="cv-lang-en">ENG</button>';
      navWrap.appendChild(toggle);
      document.getElementById('cv-lang-th').addEventListener('click', () => applyLang('th'));
      document.getElementById('cv-lang-en').addEventListener('click', () => applyLang('en'));
    }
    applyLang(lang);
    new MutationObserver(() => {
      if (!applying && lang === 'en') translateTree(document.body);
    }).observe(document.body, { childList: true, subtree: true });
  });
})();
