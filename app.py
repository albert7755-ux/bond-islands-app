"""海外債知識群島 — Streamlit 外殼（公開 repo）
這個 repo 只有外殼，島的內容放在私人 repo（Secrets 的 CONTENT_REPO），
執行時用唯讀的 GitHub 通行碼（GH_TOKEN）去讀，所以內容不會公開。

- 先輸入授權碼（存在群島 Supabase 的 island_settings，只存雜湊；讀不到時才用 Secrets 的 PORTAL_PASSWORD）
- 通過後載入 island.html，並把 Supabase 設定注入網頁
- ?game=coupon / stopwatch / forest 會開啟遊樂園島上的三款遊戲
- 私人 repo 的 posters 資料夾放成交故事島的戰報海報（檔名＝案例代號）
- ?admin=1 是固收科上傳頁（密碼雜湊存在 island_settings 的 admin_pw_sha256，讀不到才用 Secrets 的 ADMIN_PASSWORD；另要可寫入的 GH_WRITE_TOKEN）：
  上傳「債市每日聚焦」（只留近 60 天）和「發行機構簡介」，存到私人 repo 的 focus／issuers 資料夾
- ?view=focus&d=日期、?view=issuer&id=代號 是放大看的頁面
"""
import base64
import pathlib
import re
import datetime as dt
import hashlib
import io
import json
from zoneinfo import ZoneInfo

import requests
import streamlit as st
import streamlit.components.v1 as components

st.set_page_config(page_title="海外債知識群島", page_icon="🏝️", layout="wide",
                   initial_sidebar_state="collapsed")

# 遊戲檔放在私人 repo 最上層或 games 資料夾都可以，會依序找
GAMES = {
    "coupon": ["coupon.html", "games/coupon.html"],
    "stopwatch": ["stopwatch.html", "games/stopwatch.html"],
    "forest": ["forest.html", "games/forest.html"],
}

# ---------- 讀 Secrets ----------
NEED = ["PORTAL_PASSWORD", "SUPABASE_URL", "SUPABASE_ANON_KEY", "GH_TOKEN"]
try:
    have = list(st.secrets.keys())
except Exception:
    st.error("Secrets 的格式有錯，系統看不懂。最常見的原因是引號被換成彎引號（“ ”），"
             "請改成直的雙引號（\"），每一行都是 名稱 = \"值\" 的格式。")
    st.stop()
missing = [k for k in NEED if not str(st.secrets.get(k, "")).strip()]
if missing:
    st.error("Secrets 少了這幾行：" + "、".join(missing))
    st.caption("目前讀到的名稱：" + ("、".join(have) if have else "（一行都沒有，可能還沒按 Save）")
               + "。名稱要全部大寫、用底線，不能有空格或全形字。改完按 Save，等一分鐘再重新整理。")
    st.stop()
PASSWORD = str(st.secrets["PORTAL_PASSWORD"])
SB_URL = str(st.secrets["SUPABASE_URL"]).strip()
SB_KEY = str(st.secrets["SUPABASE_ANON_KEY"]).strip()
GH_TOKEN = str(st.secrets["GH_TOKEN"]).strip()
CONTENT_REPO = str(st.secrets.get("CONTENT_REPO", "albert7755-ux/bond-islands")).strip()
CONTENT_BRANCH = str(st.secrets.get("CONTENT_BRANCH", "main")).strip()


@st.cache_data(ttl=300, show_spinner=False)
def load_content(path: str) -> str:
    """從私人 repo 讀檔案。快取 5 分鐘：你在 GitHub 改了內容，最多 5 分鐘後生效。"""
    url = f"https://api.github.com/repos/{CONTENT_REPO}/contents/{path}?ref={CONTENT_BRANCH}"
    r = requests.get(url, timeout=20, headers={
        "Authorization": f"Bearer {GH_TOKEN}",
        "Accept": "application/vnd.github.raw",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    if r.status_code != 200:
        raise RuntimeError(f"{r.status_code}")
    r.encoding = "utf-8"
    return r.text


def thumb(b: bytes, w: int = 420, q: int = 50) -> bytes:
    """島上直接顯示用的縮圖（原圖另外用「看高解析」開新分頁）。轉不了就回原檔。"""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(b)).convert("RGB")
        if im.width > w:
            im = im.resize((w, round(im.height * w / im.width)))
        out = io.BytesIO()
        im.save(out, "WEBP", quality=q)
        return out.getvalue() if out.tell() < len(b) else b
    except Exception:
        return b


@st.cache_data(ttl=600, show_spinner=False)
def load_thumb(path: str, w: int = 560) -> str:
    b = gh_raw(path)
    return ("data:image/webp;base64," + base64.b64encode(thumb(b, w)).decode()) if b else ""


@st.cache_data(ttl=600, show_spinner=False)
def load_posters() -> dict:
    """讀私人 repo 的 posters 資料夾（成交故事島的戰報海報）。
    檔名就是案例代號，例如 posters/case-hl.webp。資料夾不存在就回傳空的。"""
    base = f"https://api.github.com/repos/{CONTENT_REPO}/contents/posters?ref={CONTENT_BRANCH}"
    head = {"Authorization": f"Bearer {GH_TOKEN}", "X-GitHub-Api-Version": "2022-11-28"}
    try:
        r = requests.get(base, timeout=20, headers={**head, "Accept": "application/vnd.github+json"})
        if r.status_code != 200:
            return {}
        out = {}
        mime = {"webp": "image/webp", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png"}
        for f in r.json():
            name = f.get("name", "")
            stem, _, ext = name.rpartition(".")
            if f.get("type") != "file" or ext.lower() not in mime or f.get("size", 0) > 900_000:
                continue
            b = requests.get(f["url"], timeout=20, headers={**head, "Accept": "application/vnd.github.raw"})
            if b.status_code == 200:
                out[stem] = "data:image/webp;base64," + base64.b64encode(thumb(b.content)).decode()
        return out
    except Exception:
        return {}


# ---------- 上傳資料（債市每日聚焦、發行機構簡介） ----------
ISSUERS = [("gs", "高盛集團"), ("socgen", "法國興業銀行"), ("wfc", "富國銀行"), ("db", "德意志銀行"),
           ("brk", "波克夏海瑟威"), ("axp", "美國運通"), ("aapl", "蘋果"), ("meta", "Meta"), ("googl", "Google"),
           ("amzn", "亞馬遜"), ("nvda", "輝達"), ("dis", "迪士尼"), ("sony", "Sony"), ("unh", "聯合健康集團"),
           ("gild", "吉利德科學")]
ISSUER_NAME = dict(ISSUERS)
KEEP_DAYS = 60
EARN_KEEP = 2  # 財報解讀：每家公司只留最近幾季
VIEW_KEEP = 30  # 固收觀點：保留最近幾篇
TZ = ZoneInfo("Asia/Taipei")


def gh_raw(path: str):
    """讀私人 repo 的檔案（bytes）；沒有就回傳 None。"""
    url = f"https://api.github.com/repos/{CONTENT_REPO}/contents/{path}?ref={CONTENT_BRANCH}"
    r = requests.get(url, timeout=20, headers={"Authorization": f"Bearer {GH_TOKEN}",
                                               "Accept": "application/vnd.github.raw",
                                               "X-GitHub-Api-Version": "2022-11-28"})
    return r.content if r.status_code == 200 else None


@st.cache_data(ttl=300, show_spinner=False)
def load_index(kind: str):
    """focus/index.json 是清單（新的在前）；issuers/index.json 是 {代號: {...}}。"""
    b = gh_raw(f"{kind}/index.json")
    try:
        return json.loads(b.decode("utf-8")) if b else ([] if kind == "focus" else {})
    except Exception:
        return [] if kind == "focus" else {}


@st.cache_data(ttl=300, show_spinner=False)
def load_image(path: str) -> str:
    b = gh_raw(path)
    return ("data:image/webp;base64," + base64.b64encode(b).decode()) if b else ""


@st.cache_data(ttl=300, show_spinner=False)
def load_json(path: str, default):
    b = gh_raw(path)
    try:
        return json.loads(b.decode("utf-8")) if b else default
    except Exception:
        return default


def top10_payload():
    """熱銷前十大：top10.json 是你在上傳頁填的代碼；quotes/latest.json 是龍蝦上傳報價檔時同步過來的全部報價。"""
    cfg = load_json("top10.json", {})
    items = cfg.get("items") or []
    if not items:
        return None
    q = load_json("quotes/latest.json", {})
    by = {str(b.get("code", "")).strip().upper(): b for b in q.get("bonds", [])}
    out = []
    for it in items:
        code = str(it.get("code", "")).strip().upper()
        if code:
            out.append({"code": code, "ltv": it.get("ltv", ""), "q": by.get(code)})
    return {"date": q.get("date", ""), "title": cfg.get("title", "熱銷前十大"), "items": out}


@st.cache_data(ttl=300, show_spinner=False)
def video_ids():
    """私人 repo 的 videos 資料夾：檔名＝成交故事代號，例如 videos/case-qf2.mp4"""
    head = {"Authorization": f"Bearer {GH_TOKEN}", "X-GitHub-Api-Version": "2022-11-28", "Accept": "application/vnd.github+json"}
    try:
        r = requests.get(f"https://api.github.com/repos/{CONTENT_REPO}/contents/videos?ref={CONTENT_BRANCH}", headers=head, timeout=20)
        if r.status_code != 200:
            return []
        return [f["name"][:-4] for f in r.json() if f.get("type") == "file" and f["name"].lower().endswith(".mp4")]
    except Exception:
        return []


@st.cache_data(ttl=3600, show_spinner=False, max_entries=10)
def load_video(vid: str):
    return gh_raw(f"videos/{vid}.mp4")


def recent_focus():
    cut = (dt.datetime.now(TZ).date() - dt.timedelta(days=KEEP_DAYS)).isoformat()
    return [x for x in load_index("focus") if x.get("d", "") >= cut]


def show_load_error(path: str, err: Exception) -> None:
    code = str(err)
    why = {
        "401": "GitHub 通行碼（GH_TOKEN）不對或已過期，請到 GitHub 重新產生一組，貼回 Secrets。",
        "403": "GitHub 通行碼沒有讀取權限，請確認它有勾選這個 repo，而且 Contents 設成 Read-only。",
        "404": f"在 {CONTENT_REPO} 找不到 {path}。請確認檔案有上傳、名稱和資料夾都對。",
    }.get(code, f"讀取內容失敗（{code}），請稍後重新整理。")
    st.error(why)


# ---------- 群島密碼 ----------
# 優先用 Supabase island_settings 的雜湊（只存 sha256，不存明碼；只有 service key 讀得到），
# 這樣換密碼不用動 Secrets；資料庫讀不到時才退回 Secrets 的 PORTAL_PASSWORD。
PW_SALT = "bond-islands-pw:"


def _pw_hash(pw: str) -> str:
    return hashlib.sha256((PW_SALT + pw).encode()).hexdigest()


@st.cache_data(ttl=60, show_spinner=False)
def _pw_hash_from_db(key: str = "portal_pw_sha256") -> str:
    svc = str(st.secrets.get("SUPABASE_SERVICE_KEY", "")).strip()
    if not svc:
        return ""
    try:
        r = requests.get(f"{SB_URL.rstrip('/')}/rest/v1/island_settings",
                         params={"select": "value", "key": f"eq.{key}"},
                         headers={"apikey": svc, "Authorization": f"Bearer {svc}"}, timeout=8)
        rows = r.json() if r.ok else []
        return str(rows[0]["value"]).strip() if rows else ""
    except Exception:
        return ""


PW_HASH = _pw_hash_from_db() or _pw_hash(PASSWORD)
# 處長挑戰開關：先看 Supabase island_settings 的 quiz_on（"1" 開／"0" 關），沒有設定才看 Secrets 的 QUIZ_ON
QUIZ_FLAG = (_pw_hash_from_db("quiz_on") or str(st.secrets.get("QUIZ_ON", "1"))).strip()


def pw_ok(pw: str) -> bool:
    return _pw_hash((pw or "").strip()) == PW_HASH


# 遊戲／放大看連結帶的通行碼（由目前密碼推算，換密碼就會一起失效）
TOKEN = hashlib.sha256(f"bond-islands:{PW_HASH}".encode()).hexdigest()[:20]

FULL = """
<style>
header, footer, #MainMenu, [data-testid="stToolbar"], [data-testid="stDecoration"] {display:none!important;}
.block-container {padding:0!important; max-width:100%!important;}
[data-testid="stAppViewContainer"] > .main {padding:0!important;}
iframe {display:block; width:100%; height:100dvh!important; border:0;}
</style>
"""

LOGIN_CSS = """
<style>
.stApp {background:#0e1626;}
.login {max-width:360px; margin:12vh auto 0; text-align:center; color:#e8edf6;}
.login h1 {font-size:30px; margin:0 0 6px; color:#e8edf6;}
.login p {color:#9aa7bd; font-size:14px; margin:0 0 18px;}
</style>
"""

# ---------- 授權 ----------
qp = st.query_params
if qp.get("k") == TOKEN:
    st.session_state.authed = True

if not st.session_state.get("authed"):
    st.markdown(LOGIN_CSS, unsafe_allow_html=True)
    st.markdown('<div class="login"><h1>🏝️ 海外債知識群島</h1><p>僅供內部教育訓練使用，請輸入授權碼</p></div>',
                unsafe_allow_html=True)
    _, mid, _ = st.columns([1, 2, 1])
    with mid:
        with st.form("login", border=False):
            pwd = st.text_input("授權碼", type="password", placeholder="輸入授權碼", label_visibility="collapsed")
            ok = st.form_submit_button("上島", use_container_width=True, type="primary")
        if ok:
            if pw_ok(pwd):
                st.session_state.authed = True
                st.rerun()
            else:
                st.error("授權碼不對，再試一次。")
    st.stop()

# 這個 app 自己的網址（遊戲連結要用）；Secrets 有填 APP_URL 就用它
host = ""
try:
    host = st.context.headers.get("host", "")
except Exception:
    pass
APP_URL = st.secrets.get("APP_URL", f"https://{host}/" if host else "")

# ---------- 放大看：債市每日聚焦／發行機構簡介 ----------
view = qp.get("view")
if view == "video":
    st.markdown("<style>header,footer,#MainMenu{display:none!important}.block-container{max-width:520px;padding-top:1rem}</style>",
                unsafe_allow_html=True)
    vid = qp.get("id", "")
    data = load_video(vid) if vid in video_ids() else None
    st.subheader("🎬 成交故事影片")
    if not data:
        st.info("找不到這支影片。")
    else:
        st.video(data, format="video/mp4")
    st.caption("僅供內部教育訓練使用，請勿外流。")
    st.stop()
if view == "poster":
    st.markdown("<style>header,footer,#MainMenu{display:none!important}.block-container{max-width:900px;padding-top:1rem}</style>",
                unsafe_allow_html=True)
    cid = re.sub(r"[^a-z0-9-]", "", qp.get("id", ""))
    shown = 0
    for stem in [cid] + [f"{cid}-{n}" for n in range(2, 6)]:
        src = load_image(f"posters/{stem}.webp") if cid else ""
        if src:
            st.image(src, use_container_width=True)
            shown += 1
    if not shown:
        st.info("找不到這張海報，可能已經被更新或刪除了。")
    st.caption("僅供內部教育訓練使用，請勿外流；非投資建議。")
    st.stop()
if view == "opinion":
    st.markdown("<style>header,footer,#MainMenu{display:none!important}.block-container{max-width:900px;padding-top:1rem}</style>",
                unsafe_allow_html=True)
    x = next((y for y in load_json("views/index.json", []) if y["id"] == qp.get("id", "")), None)
    if not x:
        st.info("找不到這篇固收觀點，可能已經被更新或刪除了。")
        st.stop()
    st.subheader(f"🧭 固收觀點｜{x['d']}" + (f"｜{x['title']}" if x.get("title") else ""))
    if x.get("text"):
        st.write(x["text"])
    for pth in x.get("pages", []):
        src = load_image(pth)
        if src:
            st.image(src, use_container_width=True)
    st.caption("固收科觀點，僅供內部教育訓練使用，請勿外流；非投資建議。")
    st.stop()
if view == "earn":
    st.markdown("<style>header,footer,#MainMenu{display:none!important}.block-container{max-width:900px;padding-top:1rem}</style>",
                unsafe_allow_html=True)
    x = next((y for y in load_json("earnings/index.json", []) if y["id"] == qp.get("id", "")), None)
    if not x:
        st.info("找不到這份財報解讀，可能已經被更新或刪除了。")
        st.stop()
    st.subheader(f"📑 {x['issuer']}｜{x['q']}" + (f"｜{x['title']}" if x.get("title") else ""))
    if x.get("text"):
        st.write(x["text"])
    for pth in x.get("pages", []):
        src = load_image(pth)
        if src:
            st.image(src, use_container_width=True)
    st.caption("僅供內部教育訓練使用，請勿外流；非投資建議。")
    st.stop()
if view in ("focus", "issuer"):
    st.markdown("<style>header,footer,#MainMenu{display:none!important}.block-container{max-width:900px;padding-top:1rem}</style>",
                unsafe_allow_html=True)
    if view == "focus":
        d = qp.get("d", "")
        item = next((x for x in load_index("focus") if x.get("d") == d), None)
        title = f"債市每日聚焦｜{d}" + (f"｜{item.get('title')}" if item and item.get("title") else "")
    else:
        iid = qp.get("id", "")
        item = load_index("issuers").get(iid)
        title = f"{ISSUER_NAME.get(iid, iid)}｜發行機構簡介"
    st.subheader(title)
    if not item:
        st.info("找不到這份資料，可能已經超過保留期間或被刪除了。")
        st.stop()
    if item.get("text"):
        st.write(item["text"])
    for path in item.get("pages", []):
        src = load_image(path)
        if src:
            st.image(src, use_container_width=True)
    st.caption("僅供內部教育訓練使用，請勿外流。")
    st.stop()

# ---------- 固收科上傳頁（?admin=1） ----------
if qp.get("admin") == "1":
    ADMIN_PW = str(st.secrets.get("ADMIN_PASSWORD", "")).strip()
    # 上傳頁密碼也優先用 Supabase 的雜湊（key＝admin_pw_sha256），讀不到才用 Secrets 的 ADMIN_PASSWORD
    ADMIN_SALT = "bond-islands-admin:"
    ADMIN_HASH = _pw_hash_from_db("admin_pw_sha256") or (
        hashlib.sha256((ADMIN_SALT + ADMIN_PW).encode()).hexdigest() if ADMIN_PW else "")
    WRITE_TOKEN = str(st.secrets.get("GH_WRITE_TOKEN", "")).strip()
    st.markdown("<style>header,footer,#MainMenu{display:none!important}.block-container{max-width:900px;padding-top:1rem}</style>",
                unsafe_allow_html=True)
    st.title("🏝️ 群島上傳頁")
    if not ADMIN_HASH or not WRITE_TOKEN:
        st.error("Secrets 還少了 " + "、".join([n for n, v in (("ADMIN_PASSWORD", ADMIN_HASH), ("GH_WRITE_TOKEN", WRITE_TOKEN)) if not v])
                 + "。ADMIN_PASSWORD 是這個上傳頁的密碼；GH_WRITE_TOKEN 是可以寫入 bond-islands 的 GitHub 通行碼。")
        st.stop()
    if not st.session_state.get("admin_ok"):
        with st.form("adm", border=False):
            apw = st.text_input("上傳頁密碼", type="password")
            if st.form_submit_button("進入", type="primary"):
                if hashlib.sha256((ADMIN_SALT + (apw or "").strip()).encode()).hexdigest() == ADMIN_HASH:
                    st.session_state.admin_ok = True
                    st.rerun()
                st.error("密碼不對。")
        st.stop()

    WH = {"Authorization": f"Bearer {WRITE_TOKEN}", "Accept": "application/vnd.github+json",
          "X-GitHub-Api-Version": "2022-11-28"}

    def gh_sha(path):
        r = requests.get(f"https://api.github.com/repos/{CONTENT_REPO}/contents/{path}?ref={CONTENT_BRANCH}",
                         headers=WH, timeout=20)
        return r.json().get("sha") if r.status_code == 200 else None

    def gh_put(path, data: bytes, msg):
        body = {"message": msg, "content": base64.b64encode(data).decode(), "branch": CONTENT_BRANCH}
        sha = gh_sha(path)
        if sha:
            body["sha"] = sha
        r = requests.put(f"https://api.github.com/repos/{CONTENT_REPO}/contents/{path}", headers=WH,
                         json=body, timeout=60)
        if r.status_code not in (200, 201):
            raise RuntimeError(f"寫入 {path} 失敗（{r.status_code}）：{r.text[:200]}")

    def gh_del(path, msg):
        sha = gh_sha(path)
        if sha:
            requests.delete(f"https://api.github.com/repos/{CONTENT_REPO}/contents/{path}", headers=WH,
                            json={"message": msg, "sha": sha, "branch": CONTENT_BRANCH}, timeout=30)

    def to_pages(files):
        """PDF 每頁轉成圖片；圖片直接壓縮。全部轉成 webp。"""
        from PIL import Image
        import pymupdf
        imgs = []
        for f in files:
            data = f.getvalue()
            if f.name.lower().endswith(".pdf"):
                doc = pymupdf.open(stream=data, filetype="pdf")
                for page in list(doc)[:10]:
                    pix = page.get_pixmap(dpi=120)
                    imgs.append(Image.frombytes("RGB", [pix.width, pix.height], pix.samples))
            else:
                imgs.append(Image.open(io.BytesIO(data)).convert("RGB"))
        out = []
        for im in imgs:
            if im.width > 1100:
                im = im.resize((1100, round(im.height * 1100 / im.width)))
            buf = io.BytesIO()
            im.save(buf, "WEBP", quality=72)
            out.append(buf.getvalue())
        return out

    def save_json(path, obj, msg):
        gh_put(path, json.dumps(obj, ensure_ascii=False, indent=1).encode("utf-8"), msg)

    tab13, tab12, tab11, tab1, tab10, tab6, tab8, tab2, tab9, tab3, tab4, tab5, tab7 = st.tabs(["📤 報價上傳", "🎄 聖誕抽獎", "🎯 聚餐活動", "📰 債市每日聚焦", "🧭 固收觀點", "🏆 成交分享", "💬 留言板", "🏢 發行機構簡介", "📑 財報解讀", "🔥 熱銷前十大", "📣 全島廣播", "📊 統計", "🏅 處長挑戰"])
    SB_SERVICE = str(st.secrets.get("SUPABASE_SERVICE_KEY", "")).strip()
    SBH = {"apikey": SB_SERVICE, "Authorization": f"Bearer {SB_SERVICE}", "Content-Type": "application/json"}

    def need_service():
        st.warning("Secrets 還少了 SUPABASE_SERVICE_KEY（Supabase → Project Settings → API Keys 裡的 service_role／secret key）。"
                   "它只放在 Streamlit 這邊，不會傳到理專的瀏覽器。")

    def sb_get(path):
        r = requests.get(f"{SB_URL}/rest/v1/{path}", headers=SBH, timeout=20)
        if r.status_code != 200:
            raise RuntimeError(f"{r.status_code} {r.text[:160]}")
        return r.json()
    with tab13:
        st.caption("上傳海外債報價檔（.xlsx），系統會轉交給龍蝦處理：龍蝦的配息雷達、信評比對、報價異動照常推播到 LINE，"
                   "知識島的價格、YTM、LTV 也會一起更新。跟原本 bond-upload 網頁的效果一樣。")
        _tok = str(st.secrets.get("BOND_UPLOAD_TOKEN", "") or "")
        _url = str(st.secrets.get("BOND_UPLOAD_URL", "") or "https://eln-bot.onrender.com/bond-upload")
        if not _tok:
            st.warning("還沒設定報價上傳密碼：請到 Streamlit 的 Settings → Secrets 加一行 "
                       "BOND_UPLOAD_TOKEN = \"（Render 上 eln-bot 的 BOND_UPLOAD_TOKEN）\"，存檔後重新整理。")
        _f = st.file_uploader("選擇報價檔", type=["xlsx", "xlsm"], key="bond_up_file")
        if st.button("📤 上傳報價檔", type="primary", disabled=(not _tok) or (_f is None), key="bond_up_btn"):
            _mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            _r = None
            _err = ""
            with st.spinner("上傳中⋯⋯龍蝦如果在睡覺，第一次可能要等 30 秒～1 分鐘"):
                for _try in range(2):
                    try:
                        _r = requests.post(_url, data={"token": _tok},
                                           files={"file": (_f.name, _f.getvalue(), _mime)}, timeout=180)
                        if _r.status_code < 500:
                            break
                        _err = f"龍蝦回應 {_r.status_code}"
                    except Exception as _e:
                        _err = str(_e)[:160]
                        _r = None
            if _r is None:
                st.error(f"上傳失敗：{_err}。可以稍等一下再按一次，或改用原本的 bond-upload 網頁。")
            else:
                _m = re.search(r'<div class="msg (ok|err)">(.*?)</div>', _r.text, re.S)
                if not _m:
                    st.error(f"龍蝦沒有回傳結果（HTTP {_r.status_code}），請改用原本的 bond-upload 網頁確認。")
                else:
                    _txt = re.sub(r"<[^>]+>", "", _m.group(2).replace("<br>", "\n")).strip()
                    if _m.group(1) == "ok":
                        st.success(_txt)
                        try:
                            st.cache_data.clear()
                        except Exception:
                            pass
                        st.caption("知識島的價格大約 1～5 分鐘內更新；LINE 推播會陸續收到。")
                    else:
                        st.error(_txt)

    with tab12:
        st.caption("聖誕尋寶：12/22～12/24 17:00 每天 6 個禮物，答對一題一張抽獎券；14:00、16:00 雪橇空投撿到禮物各再加一張（12/21 試玩券不列入）。"
                   "抽獎時一張券一個機會、同一人最多中一份；固收科（分行填「固收」）不列入。")
        if not SB_SERVICE:
            need_service()
        else:
            try:
                xr = sb_get("xmas_ticket?select=day,name,br,created_at&order=created_at.asc&limit=20000")
            except Exception as e:
                xr = []
                st.error(f"讀不到抽獎券（xmas_ticket）：{e}")
            cut = dt.datetime(2026, 12, 24, 17, 0, tzinfo=TZ)
            def _ok(x):
                t = dt.datetime.fromisoformat(x["created_at"].replace("Z", "+00:00"))
                return x["day"] >= "2026-12-22" and t < cut and (x.get("br") or "") != "固收" and x["name"] != "阿堡"
            formal = [x for x in xr if _ok(x)]
            test_n = sum(1 for x in xr if x["day"] == "2026-12-21")
            per = {}
            for x in formal:
                per[(x["name"], x.get("br") or "")] = per.get((x["name"], x.get("br") or ""), 0) + 1
            c1, c2, c3 = st.columns(3)
            c1.metric("正式抽獎券", len(formal))
            c2.metric("參加人數", len(per))
            c3.metric("12/21 試玩券", test_n)
            by_day = {}
            for x in formal:
                by_day[x["day"]] = by_day.get(x["day"], 0) + 1
            if by_day:
                st.caption("　".join(f"{d[5:].replace('-', '/')}：{n} 張" for d, n in sorted(by_day.items())))
            try:
                wins = sb_get("xmas_winner?select=rank,name,br,drawn_at&order=rank.asc")
            except Exception:
                wins = []
            st.markdown("**🎅 抽獎**（Krispy Kreme 聖誕歡聚甜甜圈禮盒 6 入）")
            if dt.datetime.now(TZ) < cut:
                st.info("12/24 下午 5 點後才能正式抽獎；之前可以先看名單。")
            k = st.number_input("抽幾名", 1, 50, 3)
            if wins:
                st.success("已經抽過了，得獎名單已公布在島上的聖誕月曆：")
                st.dataframe([{"名次": w["rank"], "姓名": w["name"], "分行": w["br"]} for w in wins], hide_index=True, use_container_width=True)
            redo = st.checkbox("重抽（會覆蓋上面的名單）") if wins else True
            if st.button("🎁 開始抽獎", type="primary", disabled=(dt.datetime.now(TZ) < cut) or not redo or not per):
                import random
                pool = [kk for kk, n in per.items() for _ in range(n)]
                picked = []
                rng = random.SystemRandom()
                while pool and len(picked) < int(k):
                    w = rng.choice(pool)
                    picked.append(w)
                    pool = [x for x in pool if x != w]
                requests.delete(f"{SB_URL}/rest/v1/xmas_winner?rank=gte.0", headers=SBH, timeout=20)
                r = requests.post(f"{SB_URL}/rest/v1/xmas_winner", headers=SBH, timeout=20,
                                  json=[{"rank": i + 1, "name": n, "br": b} for i, (n, b) in enumerate(picked)])
                if r.status_code in (200, 201, 204):
                    st.balloons()
                    st.success("抽好了！島上的聖誕月曆最後一格會顯示得獎名單。")
                    st.rerun()
                else:
                    st.error(f"寫入得獎名單失敗：{r.status_code} {r.text[:160]}")
            if per:
                st.markdown("**抽獎券名單**")
                st.dataframe(sorted([{"姓名": n, "分行": b, "張數": c} for (n, b), c in per.items()], key=lambda r: -r["張數"]),
                             hide_index=True, use_container_width=True)
    with tab11:
        st.caption("尋找 Winnie 執副 & Jerry 副總。理專用活動網址（群島網址後面加 ?event=1）上島；"
                   "按「開始」前兩位長官不會出現，按下後每回合自動換藏身處，最後一回合結束就自動收工。")
        if not SB_SERVICE:
            need_service()
        else:
            def ev_patch(body):
                r = requests.patch(f"{SB_URL}/rest/v1/island_event_state?id=eq.1", headers=SBH, json=body, timeout=20)
                if r.status_code not in (200, 204):
                    raise RuntimeError(f"{r.status_code} {r.text[:160]}")
            try:
                stt = (sb_get("island_event_state?id=eq.1&select=*") or [{}])[0]
            except Exception as e:
                stt = None
                st.error(f"讀不到活動開關（island_event_state）：{e}")
            if stt is not None:
                now = dt.datetime.now(dt.timezone.utc)
                rounds, rmin = int(stt.get("rounds") or 4), int(stt.get("round_min") or 5)
                started = stt.get("started_at")
                n = 0
                if stt.get("ended"):
                    st.info("🏁 目前狀態：活動已結束")
                elif not started:
                    st.info("⏳ 目前狀態：等待開始（大家可以先上島）")
                else:
                    t0 = dt.datetime.fromisoformat(started.replace("Z", "+00:00"))
                    el = (now - t0).total_seconds()
                    n = int(el // (rmin * 60)) + 1
                    if n > rounds:
                        st.info(f"🏁 目前狀態：{rounds} 回合都玩完了")
                    else:
                        left = int(rmin * 60 - (el - (n - 1) * rmin * 60))
                        st.success(f"🎯 進行中：第 {n}／{rounds} 回合，剩 {left // 60}:{left % 60:02d}（重新整理頁面更新）")
                c1, c2 = st.columns(2)
                new_rounds = c1.number_input("回合數", 1, 10, rounds)
                new_rmin = c2.number_input("每回合幾分鐘", 2, 15, rmin)
                b1, b2, b3 = st.columns(3)
                if b1.button("▶️ 開始", type="primary", use_container_width=True):
                    ev_patch({"started_at": now.isoformat(), "rounds": int(new_rounds), "round_min": int(new_rmin), "ended": False})
                    st.success("開始了！大家的手機約 5 秒內會看到第 1 回合。")
                    st.rerun()
                if b2.button("⏹ 結束", use_container_width=True):
                    ev_patch({"ended": True})
                    st.rerun()
                if b3.button("↺ 回到等待", use_container_width=True):
                    ev_patch({"started_at": None, "ended": False, "rounds": int(new_rounds), "round_min": int(new_rmin)})
                    st.rerun()
                # 今天所有回合的名單（不管按了結束或回到等待都看得到）
                st.markdown("**今天各回合名單**（全破依完成先後排序，前 5 名可領獎 🏅）")
                today = dt.datetime.now(TZ).date().isoformat()
                try:
                    rows = sb_get(f"island_event?select=round,name,br,who,found_at&day=eq.{today}&order=found_at.asc&limit=5000")
                except Exception as e:
                    rows = []
                    st.error(f"讀不到名單：{e}")
                if st.button("🔄 重新整理名單"):
                    st.rerun()
                if not rows:
                    st.caption("今天還沒有人找到長官。")
                by_round = {}
                for x in rows:
                    by_round.setdefault(x["round"], []).append(x)
                for i, rk in enumerate(sorted(by_round, key=lambda r: max(x["found_at"] for x in by_round[r]), reverse=True)):
                    xs = by_round[rk]
                    m = {}
                    for x in xs:
                        m.setdefault((x["name"], x["br"]), {})[x["who"]] = x["found_at"]
                    done = sorted([(max(v["winnie"], v["jerry"]), nm, br) for (nm, br), v in m.items() if "winnie" in v and "jerry" in v])
                    half = [(nm, br, "Winnie" if "winnie" in v else "Jerry") for (nm, br), v in m.items() if len(v) == 1]
                    t_first = dt.datetime.fromisoformat(min(x["found_at"] for x in xs).replace("Z", "+00:00")).astimezone(TZ).strftime("%H:%M")
                    lbl = f"第 {rk % 100} 回合" if rk >= 10000000 else "試玩回合"
                    with st.expander(f"{lbl}（{t_first} 起）：{len(done)} 人全破、{len(half)} 人只找到一位", expanded=(i == 0)):
                        if not done:
                            st.caption("還沒有人全破")
                        for j, (t, nm, br) in enumerate(done[:30], 1):
                            tt = dt.datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(TZ).strftime("%H:%M:%S")
                            st.write(f"{'🏅 ' if j <= 5 else ''}{j}. {nm}{'・' + br if br else ''}　{tt}")
                        if half:
                            st.caption("只找到一位：" + "、".join(f"{nm}{'・' + br if br else ''}（{w}）" for nm, br, w in half))
    with tab1:
        st.caption(f"可以傳 PDF 或圖片（可多張），也可以只打文字。島上只留近 {KEEP_DAYS} 天，超過的會自動刪掉。"
                   "已經傳過的日期，想只改發行機構或標題：選同一天、改好後按上傳，不用重傳檔案（沒選新檔案就保留原本的）。")
        with st.form("focus", clear_on_submit=True):
            day = st.date_input("日期", value=dt.datetime.now(TZ).date())
            iss = st.selectbox("發行機構（顯示成標題）", ["（不選）"] + [n for _, n in ISSUERS] + ["其他（自己打在下面）"])
            ttl = st.text_input("標題（可不填；有選發行機構就不用打）")
            txt = st.text_area("文字重點（可不填）", height=120)
            ups = st.file_uploader("檔案", type=["pdf", "png", "jpg", "jpeg", "webp"], accept_multiple_files=True)
            go = st.form_submit_button("上傳", type="primary")
        if go:
            d = day.isoformat()
            load_index.clear()
            idx = [x for x in load_index("focus")]
            old = next((x for x in idx if x.get("d") == d), None)
            title = ttl.strip() or (iss if iss not in ("（不選）", "其他（自己打在下面）") else "")
            if not ups and not txt.strip() and not (old and title):
                st.warning("檔案和文字至少要有一個（已傳過的日期，可以只改發行機構或標題）。")
            else:
                with st.spinner("上傳中…"):
                    if ups:
                        for pth in (old or {}).get("pages", []):
                            gh_del(pth, f"每日聚焦 {d}：覆蓋舊檔")
                        pages = []
                        for n, b in enumerate(to_pages(ups), 1):
                            pth = f"focus/{d}/p{n}.webp"
                            gh_put(pth, b, f"每日聚焦 {d} 第 {n} 頁")
                            pages.append(pth)
                    else:
                        pages = (old or {}).get("pages", [])
                    new_txt = txt.strip() or ((old or {}).get("text", "") if not ups else "")
                    new_title = title or ((old or {}).get("title", "") if not ups else "")
                    idx = [x for x in idx if x.get("d") != d] + [{"d": d, "title": new_title, "text": new_txt, "pages": pages}]
                    cut = (dt.datetime.now(TZ).date() - dt.timedelta(days=KEEP_DAYS)).isoformat()
                    for x in [x for x in idx if x.get("d", "") < cut]:
                        for pth in x.get("pages", []):
                            gh_del(pth, f"每日聚焦 {x['d']} 超過 {KEEP_DAYS} 天，自動刪除")
                    idx = sorted([x for x in idx if x.get("d", "") >= cut], key=lambda x: x["d"], reverse=True)
                    save_json("focus/index.json", idx, f"每日聚焦清單更新（{d}）")
                    load_index.clear()
                st.success(f"{d} 上傳完成，約 5 分鐘內島上就會更新。")
        st.divider()
        st.markdown("**目前島上的每日聚焦**")
        for x in load_index("focus"):
            c1, c2 = st.columns([5, 1])
            c1.write(f"{x['d']}　{x.get('title', '')}　（{len(x.get('pages', []))} 頁）")
            if c2.button("刪除", key="delf" + x["d"]):
                for pth in x.get("pages", []):
                    gh_del(pth, f"刪除每日聚焦 {x['d']}")
                save_json("focus/index.json", [y for y in load_index("focus") if y["d"] != x["d"]], f"刪除每日聚焦 {x['d']}")
                load_index.clear()
                st.rerun()
    with tab10:
        st.caption(f"固收科自己寫的觀點（週報、月報、專題都可以）。可以傳 PDF 或圖片，也可以只打文字。"
                   f"島上保留最近 {VIEW_KEEP} 篇，最新的一篇會直接顯示在「每日聚焦・固收觀點」那棟。")
        with st.form("opinion", clear_on_submit=True):
            vday = st.date_input("日期", value=dt.datetime.now(TZ).date(), key="vday")
            vttl = st.text_input("標題（必填，例如：11 月固收觀點｜降息循環下的長率布局）")
            vtxt = st.text_area("重點（會直接顯示在島上，可不填）", height=160)
            vups = st.file_uploader("檔案", type=["pdf", "png", "jpg", "jpeg", "webp"], accept_multiple_files=True, key="vups")
            vgo = st.form_submit_button("上傳", type="primary")
        if vgo:
            if not vttl.strip():
                st.warning("請填標題。")
            elif not vups and not vtxt.strip():
                st.warning("檔案和重點文字至少要有一個。")
            else:
                with st.spinner("上傳中…"):
                    vid = "v" + dt.datetime.now(TZ).strftime("%Y%m%d%H%M%S")
                    pages = []
                    for n, b in enumerate(to_pages(vups or []), 1):
                        pth = f"views/{vid}/p{n}.webp"
                        gh_put(pth, b, f"固收觀點 {vttl.strip()} 第 {n} 頁")
                        pages.append(pth)
                    load_json.clear()
                    vidx = load_json("views/index.json", []) + [{"id": vid, "d": vday.isoformat(), "title": vttl.strip(),
                                                                  "text": vtxt.strip(), "pages": pages}]
                    vidx = sorted(vidx, key=lambda x: (x["d"], x["id"]), reverse=True)
                    for x in vidx[VIEW_KEEP:]:
                        for pth in x.get("pages", []):
                            gh_del(pth, f"固收觀點 {x['title']} 超過 {VIEW_KEEP} 篇，自動刪除")
                    save_json("views/index.json", vidx[:VIEW_KEEP], f"固收觀點清單更新（{vttl.strip()}）")
                    load_json.clear()
                st.success("上傳完成，約 5 分鐘內島上就會更新。")
        st.divider()
        st.markdown("**目前島上的固收觀點**")
        for x in load_json("views/index.json", []):
            c1, c2 = st.columns([5, 1])
            c1.write(f"{x['d']}　{x.get('title', '')}　（{len(x.get('pages', []))} 頁）")
            if c2.button("刪除", key="delv" + x["id"]):
                for pth in x.get("pages", []):
                    gh_del(pth, f"刪除固收觀點 {x['title']}")
                load_json.clear()
                save_json("views/index.json", [y for y in load_json("views/index.json", []) if y["id"] != x["id"]],
                          f"刪除固收觀點 {x['title']}")
                load_json.clear()
                st.rerun()
    with tab2:
        st.caption("選一家發行機構，傳 PDF 或圖片，或打一段文字簡介。再傳一次會覆蓋舊的。")
        with st.form("issuer", clear_on_submit=True):
            iid = st.selectbox("發行機構", [i for i, _ in ISSUERS], format_func=lambda i: ISSUER_NAME[i])
            txt2 = st.text_area("文字簡介（可不填）", height=120)
            ups2 = st.file_uploader("檔案", type=["pdf", "png", "jpg", "jpeg", "webp"], accept_multiple_files=True, key="iu")
            go2 = st.form_submit_button("上傳", type="primary")
        if go2:
            if not ups2 and not txt2.strip():
                st.warning("檔案和文字至少要有一個。")
            else:
                with st.spinner("上傳中…"):
                    load_index.clear()
                    idx = dict(load_index("issuers"))
                    for pth in idx.get(iid, {}).get("pages", []):
                        gh_del(pth, f"{ISSUER_NAME[iid]} 簡介：覆蓋舊檔")
                    pages = []
                    for n, b in enumerate(to_pages(ups2 or []), 1):
                        pth = f"issuers/{iid}/p{n}.webp"
                        gh_put(pth, b, f"{ISSUER_NAME[iid]} 簡介第 {n} 頁")
                        pages.append(pth)
                    idx[iid] = {"text": txt2.strip(), "pages": pages, "updated": dt.datetime.now(TZ).date().isoformat()}
                    save_json("issuers/index.json", idx, f"{ISSUER_NAME[iid]} 簡介更新")
                    load_index.clear()
                st.success(f"{ISSUER_NAME[iid]} 簡介上傳完成，約 5 分鐘內島上就會更新。")
        st.divider()
        st.markdown("**已有簡介的發行機構**")
        idx = load_index("issuers")
        for i, n in ISSUERS:
            if i in idx:
                c1, c2 = st.columns([5, 1])
                c1.write(f"{n}　（{len(idx[i].get('pages', []))} 頁，{idx[i].get('updated', '')} 更新）")
                if c2.button("刪除", key="deli" + i):
                    for pth in idx[i].get("pages", []):
                        gh_del(pth, f"刪除 {n} 簡介")
                    save_json("issuers/index.json", {k: v for k, v in idx.items() if k != i}, f"刪除 {n} 簡介")
                    load_index.clear()
                    st.rerun()
    with tab9:
        st.caption(f"上傳發行機構的財報會議紀要或財報解讀（PDF 或圖片），會出現在本月主推島「本季主推發行機構」的「📑 財報解讀」。"
                   f"每家公司只留最近 {EARN_KEEP} 季，舊的自動刪除。「重點」欄打的字會直接顯示在島上，可不填。")
        with st.form("earn", clear_on_submit=True):
            c1, c2 = st.columns(2)
            pick = c1.selectbox("發行機構", ["（自己打）"] + [n for _, n in ISSUERS])
            own = c2.text_input("自己打發行機構名稱", placeholder="例如 輝瑞")
            c3, c4 = st.columns(2)
            qtr = c3.text_input("哪一季", placeholder="例如 2026Q3")
            ttl9 = c4.text_input("標題（可不填）", placeholder="例如 第三季財報會議重點")
            txt9 = st.text_area("重點（可不填，會直接顯示在島上）", height=160)
            ups9 = st.file_uploader("檔案（PDF 或圖片，可多張）", type=["pdf", "png", "jpg", "jpeg", "webp"], accept_multiple_files=True, key="eu")
            go10 = st.form_submit_button("上傳", type="primary")
        if go10:
            iss = own.strip() or (pick if pick != "（自己打）" else "")
            if not iss or not qtr.strip() or not ups9:
                st.warning("發行機構、哪一季、檔案都要有。")
            else:
                with st.spinner("上傳中…"):
                    load_json.clear()
                    idx = list(load_json("earnings/index.json", []))
                    eid = "e" + dt.datetime.now(TZ).strftime("%Y%m%d%H%M%S")
                    pages = []
                    for n, b in enumerate(to_pages(ups9), 1):
                        pth = f"earnings/{eid}/p{n}.webp"
                        gh_put(pth, b, f"財報解讀 {iss} {qtr.strip()} 第 {n} 頁")
                        pages.append(pth)
                    same = [x for x in idx if x["issuer"] == iss and x["q"] == qtr.strip()]
                    for x in same:
                        for pth in x.get("pages", []):
                            gh_del(pth, f"財報解讀 {iss} {qtr.strip()}：覆蓋舊檔")
                    idx = [x for x in idx if x not in same]
                    idx.append({"id": eid, "issuer": iss, "q": qtr.strip(), "title": ttl9.strip(), "text": txt9.strip(),
                                "pages": pages, "added": dt.datetime.now(TZ).date().isoformat()})
                    mine = sorted([x for x in idx if x["issuer"] == iss], key=lambda x: x["q"], reverse=True)
                    for x in mine[EARN_KEEP:]:
                        for pth in x.get("pages", []):
                            gh_del(pth, f"財報解讀 {iss} {x['q']} 超過 {EARN_KEEP} 季，自動刪除")
                        idx.remove(x)
                    save_json("earnings/index.json", idx, f"財報解讀清單更新：{iss} {qtr.strip()}")
                    load_json.clear()
                st.success(f"{iss} {qtr.strip()} 上傳完成，約 5 分鐘內島上就會更新。")
        st.divider()
        st.markdown("**目前的財報解讀**")
        for x in sorted(load_json("earnings/index.json", []), key=lambda x: (x["issuer"], x["q"])):
            c1, c2 = st.columns([5, 1])
            c1.write(f"{x['issuer']}　{x['q']}　{x.get('title', '')}（{len(x.get('pages', []))} 頁）")
            if c2.button("刪除", key="dele" + x["id"]):
                for pth in x.get("pages", []):
                    gh_del(pth, f"刪除財報解讀 {x['issuer']} {x['q']}")
                save_json("earnings/index.json", [y for y in load_json("earnings/index.json", []) if y["id"] != x["id"]],
                          f"刪除財報解讀 {x['issuer']} {x['q']}")
                load_json.clear()
                st.rerun()
    with tab3:
        st.caption("依排名填產品代碼（WMBB 開頭），價格、YTM、評等等等會自動從每天上傳的報價檔帶入。"
                   "LTV 報價檔沒有，要自己填（例如 0.75），不填就顯示「－」。")
        load_json.clear()
        cur = load_json("top10.json", {})
        cur_items = (cur.get("items") or []) + [{}] * 10
        q = load_json("quotes/latest.json", {})
        by = {str(b.get("code", "")).strip().upper(): b for b in q.get("bonds", [])}
        st.info(f"目前報價日期：{q.get('date') or '還沒有同步過'}（共 {len(by)} 檔）")
        with st.form("top10"):
            ttl3 = st.text_input("標題", value=cur.get("title", "熱銷前十大"))
            rows = []
            for k in range(10):
                c1, c2, c3 = st.columns([3, 1, 4])
                code = c1.text_input(f"第 {k + 1} 名代碼", value=cur_items[k].get("code", ""), key=f"tc{k}")
                ltv = c2.text_input("LTV", value=str(cur_items[k].get("ltv", "")), key=f"tl{k}")
                hit = by.get(code.strip().upper()) if code.strip() else None
                c3.markdown(f"<div style='padding-top:30px;font-size:13px'>{'✅ ' + hit['name'] if hit else ('⚠️ 報價檔找不到' if code.strip() else '')}</div>",
                            unsafe_allow_html=True)
                rows.append((code.strip().upper(), ltv.strip()))
            go3 = st.form_submit_button("儲存", type="primary")
        if go3:
            items = [{"code": c, "ltv": l} for c, l in rows if c]
            save_json("top10.json", {"title": ttl3.strip() or "熱銷前十大", "items": items},
                      f"熱銷前十大更新（{len(items)} 檔）")
            load_json.clear()
            st.success(f"已儲存 {len(items)} 檔，約 5 分鐘內島上就會更新。")
    with tab6:
        KEYS = {1: "第一把鑰匙・傳承", 2: "第二把鑰匙・資產活化", 3: "第三把鑰匙・客戶的擔心", 4: "第四把鑰匙・換券"}
        st.caption("自己把成交分享放上成交故事島：填好送出，約 5 分鐘內島上就會出現，也會排上 LIVE 跑馬燈和成交日誌。"
                   "「成交拆解」會先顯示戰報原文的前幾段當重點；之後把這篇丟給 Claude，可以補上完整拆解。")
        with st.form("case", clear_on_submit=True):
            c1, c2 = st.columns(2)
            br = c1.text_input("分行", placeholder="例如 大直分行")
            who = c2.text_input("姓名／稱呼", placeholder="例如 RM4 尚曄")
            ttl6 = st.text_input("標題", placeholder="例如 債券極速轉向")
            c3, c4 = st.columns(2)
            amt = c3.text_input("金額（可不填）", placeholder="例如 USD 53 萬")
            inc = c4.text_input("副標（可不填）", placeholder="例如 新券 YTM 5.51%")
            key = st.selectbox("放在哪一把鑰匙", list(KEYS), format_func=lambda k: KEYS[k])
            raw6 = st.text_area("戰報原文（整段貼上）", height=220)
            pst = st.file_uploader("海報（可不傳）", type=["png", "jpg", "jpeg", "webp"], key="cpst")
            go6 = st.form_submit_button("送出", type="primary")
        if go6:
            if not ttl6.strip() or not raw6.strip():
                st.warning("標題和戰報原文一定要填。")
            else:
                with st.spinner("上傳中…"):
                    cid = "up-" + dt.datetime.now(TZ).strftime("%Y%m%d%H%M%S")
                    has_pst = False
                    if pst is not None:
                        from PIL import Image
                        im = Image.open(io.BytesIO(pst.getvalue())).convert("RGB")
                        if im.width > 760:
                            im = im.resize((760, round(im.height * 760 / im.width)))
                        buf = io.BytesIO()
                        im.save(buf, "WEBP", quality=78)
                        gh_put(f"posters/{cid}.webp", buf.getvalue(), f"成交分享海報 {ttl6.strip()}")
                        has_pst = True
                    load_json.clear()
                    lst = list(load_json("cases/index.json", []))
                    lst.append({"id": cid, "key": key, "br": br.strip(), "who": who.strip(), "title": ttl6.strip(),
                                "amt": amt.strip(), "inc": inc.strip(), "raw": raw6.strip(), "poster": has_pst,
                                "added": dt.datetime.now(TZ).date().isoformat()})
                    save_json("cases/index.json", lst, f"新增成交分享：{ttl6.strip()}")
                    load_json.clear()
                    load_posters.clear()
                st.success(f"「{ttl6.strip()}」已送出，約 5 分鐘內島上就會出現。")
        st.divider()
        st.markdown("**自己上傳的成交分享**")
        lst = load_json("cases/index.json", [])
        if not lst:
            st.caption("還沒有。")
        for c in reversed(lst):
            c1, c2 = st.columns([5, 1])
            c1.write(f"{c.get('added', '')}　{c.get('br', '')}・{c.get('who', '')}｜{c.get('title', '')}　（{KEYS.get(c.get('key'), '')}）")
            if c2.button("刪除", key="delc" + c["id"]):
                if c.get("poster"):
                    gh_del(f"posters/{c['id']}.webp", f"刪除成交分享海報 {c.get('title', '')}")
                save_json("cases/index.json", [x for x in lst if x["id"] != c["id"]], f"刪除成交分享：{c.get('title', '')}")
                load_json.clear()
                load_posters.clear()
                st.rerun()
        st.divider()
        st.markdown("### 🎬 成交故事影片")
        st.caption("選一篇成交故事、上傳 MP4，島上那篇就會多一個「🎬 影片」分頁。同一篇再傳一次會覆蓋。影片會自動壓縮，建議 3 分鐘以內。")
        import re as _re
        opts = {}
        try:
            src = load_content("island.html")
            for m in _re.finditer(r"\{id:'(case-[a-z0-9]+)',key:(\d),full:[a-z]+,br:'([^']*)',who:'([^']*)',title:'([^']*)'", src):
                opts[m.group(1)] = f"{m.group(3)}・{m.group(4)}｜{m.group(5)}" if m.group(4) else f"{m.group(3)}｜{m.group(5)}"
        except Exception:
            pass
        for c in load_json("cases/index.json", []):
            opts[c["id"]] = f"{c.get('br', '')}・{c.get('who', '')}｜{c.get('title', '')}（自己上傳）"
        have = set(video_ids())
        with st.form("video", clear_on_submit=True):
            ids = list(reversed(list(opts)))
            cid = st.selectbox("哪一篇成交故事", ids, format_func=lambda i: ("🎬 " if i in have else "") + opts[i]) if ids else None
            vf = st.file_uploader("影片（MP4／MOV）", type=["mp4", "mov", "m4v"], key="vup")
            go9 = st.form_submit_button("上傳影片", type="primary")
        if go9:
            if not cid or vf is None:
                st.warning("請選成交故事並選影片檔。")
            else:
                with st.spinner("壓縮並上傳中，影片較大時要等一下…"):
                    import shutil, subprocess, tempfile, os as _os
                    raw = vf.getvalue()
                    data = raw
                    if shutil.which("ffmpeg"):
                        with tempfile.TemporaryDirectory() as td:
                            ip, op = _os.path.join(td, "in"), _os.path.join(td, "out.mp4")
                            open(ip, "wb").write(raw)
                            r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", ip, "-vf", "scale='min(720,iw)':-2",
                                                "-c:v", "libx264", "-crf", "27", "-preset", "veryfast", "-c:a", "aac", "-b:a", "96k",
                                                "-movflags", "+faststart", op], capture_output=True, timeout=600)
                            if r.returncode == 0 and _os.path.exists(op):
                                data = open(op, "rb").read()
                    if len(data) > 45_000_000:
                        st.error(f"影片壓縮後還有 {len(data) / 1e6:.0f}MB，太大了（上限約 45MB）。請剪短一點再傳。")
                    else:
                        gh_put(f"videos/{cid}.mp4", data, f"成交故事影片：{opts[cid]}")
                        video_ids.clear()
                        load_video.clear()
                        st.success(f"已上傳（{len(data) / 1e6:.1f}MB），約 5 分鐘內島上「{opts[cid]}」就會出現影片分頁。")
        if have:
            st.markdown("**已有影片的成交故事**")
            for vid in sorted(have):
                c1, c2 = st.columns([5, 1])
                c1.write(opts.get(vid, vid))
                if c2.button("刪除", key="delv" + vid):
                    gh_del(f"videos/{vid}.mp4", f"刪除成交故事影片 {vid}")
                    video_ids.clear()
                    st.rerun()
    with tab4:
        st.caption("送出後，島上所有人 1 分鐘內會在畫面上方看到金色橫幅「📣 固收科：…」，聊天視窗也會出現。"
                   "到了設定的時間會自動消失。只有固收科能從這裡發，理專的附近聊天不受影響。")
        if not SB_SERVICE:
            need_service()
        else:
            now = dt.datetime.now(TZ)
            with st.form("ann", clear_on_submit=True):
                msg = st.text_area("廣播內容（最多 200 字，勿含客戶資料）", max_chars=200, height=100)
                c1, c2 = st.columns(2)
                ud = c1.date_input("顯示到（日期）", value=now.date())
                ut = c2.time_input("顯示到（時間）", value=dt.time(18, 0))
                go4 = st.form_submit_button("送出廣播", type="primary")
            if go4:
                until = dt.datetime.combine(ud, ut, tzinfo=TZ)
                if not msg.strip():
                    st.warning("請輸入廣播內容。")
                elif until <= now:
                    st.warning("顯示到的時間要晚於現在。")
                else:
                    r = requests.post(f"{SB_URL}/rest/v1/island_announce", headers=SBH, timeout=20,
                                      json={"msg": msg.strip(), "until": until.isoformat()})
                    if r.status_code in (200, 201, 204):
                        st.success(f"已廣播，顯示到 {until:%m/%d %H:%M}。")
                    else:
                        st.error(f"送出失敗（{r.status_code}）：{r.text[:200]}。如果是第一次用，請先在 Supabase 執行設定 SQL。")
            st.divider()
            st.markdown("**目前還在顯示的廣播**")
            try:
                rows = sb_get("island_announce?select=id,msg,until,created_at&until=gt." + now.isoformat().replace("+", "%2B")
                              + "&order=created_at.desc")
                if not rows:
                    st.caption("沒有。")
                for a in rows:
                    u = dt.datetime.fromisoformat(a["until"]).astimezone(TZ)
                    c1, c2 = st.columns([5, 1])
                    c1.write(f"{a['msg']}　（到 {u:%m/%d %H:%M}）")
                    if c2.button("撤下", key=f"ann{a['id']}"):
                        requests.patch(f"{SB_URL}/rest/v1/island_announce?id=eq.{a['id']}", headers=SBH, timeout=20,
                                       json={"until": now.isoformat()})
                        st.rerun()
            except Exception as e:
                st.error(f"讀不到廣播（{e}）。如果是第一次用，請先在 Supabase 執行設定 SQL。")
    with tab5:
        st.caption("匿名統計：只記這台裝置的隨機代號，不記名字。同一個人用手機和電腦會算兩台裝置。")
        if not SB_SERVICE:
            need_service()
        else:
            try:
                daily = sb_get("stats_daily?select=*&limit=60")
                top = sb_get("stats_top?select=*&limit=30")
                if daily:
                    last7 = daily[:7]
                    c1, c2, c3 = st.columns(3)
                    c1.metric("今天上島人次", daily[0]["上島人次"] if daily[0]["日期"] == dt.datetime.now(TZ).date().isoformat() else 0)
                    c2.metric("近 7 天上島人次", sum(x["上島人次"] for x in last7))
                    c3.metric("近 7 天點開內容", sum(x["點開內容次數"] for x in last7))
                    st.markdown("**每天**")
                    st.bar_chart({x["日期"]: x["上島人次"] for x in reversed(daily)})
                    st.dataframe(daily, use_container_width=True, hide_index=True)
                else:
                    st.info("還沒有資料。有人上島後就會出現。")
                st.markdown("**最熱門的內容（累計）**")
                if top:
                    st.dataframe(top, use_container_width=True, hide_index=True)
            except Exception as e:
                st.error(f"讀不到統計（{e}）。如果是第一次用，請先在 Supabase 執行設定 SQL。")
    with tab8:
        st.caption("回覆會顯示在島上那則留言底下（「官方回覆」）。置頂的排最前面；隱藏後大家看不到，但資料還在；刪除就永久刪掉。")
        if not SB_SERVICE:
            need_service()
        else:
            try:
                rows = sb_get("island_board?select=id,created_at,name,branch,category,topic,body,reply,pinned,hidden&order=created_at.desc&limit=200")
                only_new = st.checkbox("只看還沒回覆的", value=False)
                shown = [r for r in rows if not (only_new and r.get("reply"))]
                st.caption(f"共 {len(rows)} 則，還沒回覆 {sum(1 for r in rows if not r.get('reply'))} 則。")
                for r in shown:
                    t = dt.datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")).astimezone(TZ)
                    tags = ("📌 置頂　" if r.get("pinned") else "") + ("🙈 已隱藏　" if r.get("hidden") else "")
                    with st.container(border=True):
                        st.markdown(f"**{r['category']}**{'　#' + r['topic'] if r.get('topic') else ''}　·　"
                                    f"{r['name']}{'・' + r['branch'] if r.get('branch') else ''}　·　{t:%m/%d %H:%M}　{tags}")
                        st.write(r["body"])
                        rid = r["id"]
                        rp = st.text_area("官方回覆", value=r.get("reply") or "", key=f"rp{rid}", height=80)
                        c1, c2, c3, c4 = st.columns(4)
                        if c1.button("儲存回覆", key=f"sv{rid}", type="primary"):
                            body = {"reply": rp.strip() or None, "replied_at": dt.datetime.now(TZ).isoformat() if rp.strip() else None}
                            requests.patch(f"{SB_URL}/rest/v1/island_board?id=eq.{rid}", headers=SBH, json=body, timeout=20)
                            st.rerun()
                        if c2.button("取消置頂" if r.get("pinned") else "置頂", key=f"pn{rid}"):
                            requests.patch(f"{SB_URL}/rest/v1/island_board?id=eq.{rid}", headers=SBH, json={"pinned": not r.get("pinned")}, timeout=20)
                            st.rerun()
                        if c3.button("取消隱藏" if r.get("hidden") else "隱藏", key=f"hd{rid}"):
                            requests.patch(f"{SB_URL}/rest/v1/island_board?id=eq.{rid}", headers=SBH, json={"hidden": not r.get("hidden")}, timeout=20)
                            st.rerun()
                        if c4.button("刪除", key=f"dl{rid}"):
                            st.session_state[f"cf{rid}"] = True
                        if st.session_state.get(f"cf{rid}"):
                            st.warning("確定要永久刪除這則留言嗎？")
                            d1, d2 = st.columns(2)
                            if d1.button("確定刪除", key=f"dy{rid}"):
                                requests.delete(f"{SB_URL}/rest/v1/island_board?id=eq.{rid}", headers=SBH, timeout=20)
                                st.session_state.pop(f"cf{rid}", None)
                                st.rerun()
                            if d2.button("取消", key=f"dn{rid}"):
                                st.session_state.pop(f"cf{rid}", None)
                                st.rerun()
                if not shown:
                    st.info("沒有留言。")
            except Exception as e:
                st.error(f"讀不到留言（{e}）。")
    with tab7:
        st.caption("處長巡島挑戰的成績。答對 10 分、答錯 3 分，一天找齊 5 位處長再加 10 分；每月 1 日起算、累計到月底。"
                   "目前" + ("已對所有人開放（要暫停請跟 Claude 說，改 island_settings 的 quiz_on）。" if QUIZ_FLAG != "0"
                            else "暫停中：只有網址加 ?quiz=1 的人看得到。")
                   + "分行填「固收」的固收科同仁不列入排名（島上和這裡都一樣）。")
        if not SB_SERVICE:
            need_service()
        else:
            today = dt.datetime.now(TZ).date()
            mode = st.radio("統計區間", ["整個月（累計到月底）", "單週"], horizontal=True)
            wk = st.date_input("看哪個月／哪一週（選期間內任一天）", value=today)
            if mode.startswith("整個月"):
                start = wk.replace(day=1)
                end = (start + dt.timedelta(days=32)).replace(day=1)
            else:
                start = wk - dt.timedelta(days=wk.weekday())
                end = start + dt.timedelta(days=7)
            try:
                rows = sb_get(f"island_quiz?select=name,br,day,boss,ok,pts&day=gte.{start}&day=lt.{end}&limit=20000")
                agg = {}
                rows = [r for r in rows if (r.get("br") or "").strip() != "固收"]
                for r in rows:
                    k = (r["name"], r.get("br") or "")
                    a = agg.setdefault(k, {"days": {}, "ok": 0, "n": 0, "pts": 0})
                    a["days"][r["day"]] = a["days"].get(r["day"], 0) + 1
                    a["n"] += 1
                    a["ok"] += 1 if r["ok"] else 0
                    a["pts"] += r["pts"]
                table = []
                for (n, b), a in agg.items():
                    full = sum(1 for c in a["days"].values() if c == 5)
                    table.append({"姓名": n, "分行": b, "分數": a["pts"] + 10 * full, "答題數": a["n"], "答對": a["ok"],
                                  "答對率": f"{a['ok'] / a['n']:.0%}" if a["n"] else "-", "全勤天數": full, "上島天數": len(a["days"])})
                table.sort(key=lambda x: (-x["分數"], -x["答對"]))
                for i, t in enumerate(table, 1):
                    t["名次"] = i
                st.markdown(f"**{start:%m/%d}～{end - dt.timedelta(days=1):%m/%d}**　共 {len(table)} 人、{len(rows)} 題")
                if table:
                    cols = ["名次", "姓名", "分行", "分數", "答題數", "答對", "答對率", "全勤天數", "上島天數"]
                    st.dataframe([{c: t[c] for c in cols} for t in table], use_container_width=True, hide_index=True)
                    import csv
                    buf = io.StringIO()
                    w = csv.DictWriter(buf, fieldnames=cols)
                    w.writeheader()
                    for t in table:
                        w.writerow({c: t[c] for c in cols})
                    st.download_button("下載 Excel 可開的 CSV", ("\ufeff" + buf.getvalue()).encode("utf-8"),
                                       file_name=f"處長挑戰_{start}_{end - dt.timedelta(days=1)}.csv", mime="text/csv")
                else:
                    st.info("這段期間還沒有人答題。")
            except Exception as e:
                st.error(f"讀不到成績（{e}）。如果是第一次用，請先在 Supabase 執行處長挑戰的設定 SQL。")
    st.stop()

# ---------- 遊樂園島的三款遊戲 ----------
game = qp.get("game")
if game in GAMES:
    html, last_err = None, None
    for path in GAMES[game]:
        try:
            html = load_content(path)
            break
        except Exception as e:
            last_err = e
            if str(e) != "404":
                break
    if html is None:
        show_load_error(GAMES[game][0], last_err)
        st.stop()
    st.markdown(FULL, unsafe_allow_html=True)
    components.html(html, height=860, scrolling=True)
    st.stop()

# ---------- 群島 ----------
try:
    html = load_content("island.html")
except Exception as e:
    show_load_error("island.html", e)
    st.stop()

st.markdown(FULL, unsafe_allow_html=True)
if not html.lstrip().lower().startswith("<!doctype"):
    html = ('<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            '<style>body{margin:0;font:14px system-ui,sans-serif}</style></head><body>' + html + '</body></html>')
# 處長巡島挑戰（處長隨堂考）：開關存在 Supabase island_settings 的 quiz_on；網址加 ?quiz=1 可自己預覽
QUIZ_ON = QUIZ_FLAG != "0" or qp.get("quiz") == "1"
cfg = {"url": SB_URL, "key": SB_KEY, "app": APP_URL, "k": TOKEN, "quiz": QUIZ_ON,
       "event": qp.get("event") == "1"}  # 聚餐活動：網址加 ?event=1 才會出現找 Winnie & Jerry
posters = load_posters()
days = recent_focus()
focus = {"days": [{"d": x["d"], "title": x.get("title", ""), "text": x.get("text", "")[:3000]} for x in days], "latest": None}  # text 給島上關鍵字搜尋用
if days:
    L = days[0]
    focus["latest"] = {"d": L["d"], "title": L.get("title", ""), "text": L.get("text", ""),
                       "imgs": [u for u in (load_thumb(p, 600) for p in L.get("pages", [])[:4]) if u]}
top10 = top10_payload()
up_cases = load_json("cases/index.json", [])
videos = video_ids()
earn = [{k: x.get(k, "") for k in ("id", "issuer", "q", "title", "text")} for x in load_json("earnings/index.json", [])]
issuers = {k: {"text": v.get("text", ""), "pages": v.get("pages", [])} for k, v in load_index("issuers").items()}
vlist = load_json("views/index.json", [])
views = {"list": [{"id": x.get("id", ""), "d": x.get("d", ""), "title": x.get("title", ""), "text": x.get("text", "")[:3000]} for x in vlist], "latest": None}
if vlist:
    V = vlist[0]
    views["latest"] = {"id": V["id"], "d": V["d"], "title": V.get("title", ""), "text": V.get("text", ""),
                       "imgs": [u for u in (load_thumb(p, 600) for p in V.get("pages", [])[:3]) if u]}
@st.cache_resource(show_spinner=False)
def _vendor(name: str) -> str:
    return (pathlib.Path(__file__).parent / "vendor" / name).read_text(encoding="utf-8")


def inline_three(h: str) -> str:
    for tag, f in ((r'<script src="https://cdnjs\.cloudflare\.com/ajax/libs/three\.js/r128/three\.min\.js"></script>', "three-r128.min.js"),
                   (r'<script src="https://cdn\.jsdelivr\.net/npm/three@0\.128\.0/examples/js/controls/OrbitControls\.js"></script>', "OrbitControls-r128.js")):
        try:
            code = _vendor(f)
            h = re.sub(tag, lambda m: "<script>" + code + "</script>", h, count=1)
        except Exception:
            pass
    return h


def js(o):
    return json.dumps(o, ensure_ascii=False).replace("</", "<\\/")


html = html.replace("/*__ISLAND_CONFIG__*/",
                    "window.ISLAND_CFG=" + json.dumps(cfg) + ";window.ISLAND_POSTERS=" + json.dumps(posters)
                    + ";window.ISLAND_FOCUS=" + js(focus)
                    + ";window.ISLAND_ISSUERS=" + js(issuers)
                    + ";window.ISLAND_TOP10=" + js(top10)
                    + ";window.ISLAND_CASES=" + js(up_cases)
                    + ";window.ISLAND_VIDEOS=" + js(videos)
                    + ";window.ISLAND_EARN=" + js(earn)
                    + ";window.ISLAND_VIEWS=" + js(views) + ";", 1)
# 3D 引擎直接內嵌，不向外部 CDN 下載（行內網路可能擋 cdnjs / jsdelivr）
html = inline_three(html)
components.html(html, height=860, scrolling=False)
