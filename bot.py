"""Bot Telegram tu dong quet tin bat dong san. Chi can Python 3.9+, khong can cai them thu vien."""
import configparser
import html
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

THU_MUC = Path(__file__).resolve().parent
FILE_CAU_HINH = Path(os.environ.get("BOT_CONFIG", THU_MUC / "cau_hinh.ini"))
DU_LIEU = Path(os.environ.get("BOT_DATA", THU_MUC / "du_lieu"))
FILE_NHO = Path(os.environ.get("BOT_NHO", THU_MUC / "tin_da_gui.json"))
API = os.environ.get("BOT_API", "https://api.telegram.org")
VN = timezone(timedelta(hours=7))
LOI_LIEN_TIEP = 4  # bao loi sau 4 luot hong lien tiep (~1 tieng)


class LoiTelegram(Exception):
    def __init__(self, ma, mo_ta):
        super().__init__(f"Telegram báo lỗi {ma}: {mo_ta}")
        self.ma = ma


def log(s):
    print(f"[{datetime.now(VN):%d/%m %H:%M:%S}] {s}", flush=True)


# ---------- Cau hinh ----------
class CauHinh:
    def __init__(self):
        c = configparser.ConfigParser(interpolation=None, delimiters=("=",))
        c.optionxform = str
        c.read(FILE_CAU_HINH, encoding="utf-8-sig")
        b = c["bot"]
        self.chu_ky = max(5, b.getint("quet_moi_phut", 15))
        self.gio_bat_dau = b.getint("gio_bat_dau", 6)
        self.gio_ket_thuc = b.getint("gio_ket_thuc", 23)
        self.tuoi_toi_da = b.getint("bo_tin_cu_hon_gio", 24)
        self.toi_da = min(20, max(1, b.getint("so_tin_moi_bai", 10)))
        self.noi_nhan = b.get("noi_nhan", "").strip()
        tach = lambda k: [chuan(x) for x in b.get(k, "").split(",") if x.strip()]
        self.chi_lay = tach("chi_lay_tin_co_tu")
        self.loai_bo = tach("bo_tin_co_tu")
        self.nguon = []  # (ten bao, url)
        for ten, url in c["nguon"].items():
            self.nguon.append((ten.split("|")[0].strip(), url.strip()))

    def dang_nghi(self, luc):
        g = luc.hour
        a, b = self.gio_bat_dau, self.gio_ket_thuc
        return not (a <= g < b if a < b else g >= a or g < b)


# ---------- Xu ly chu ----------
def chuan(s):
    """Chu thuong, NFC, bo dau cau; giu dau tieng Viet de khong nham tu."""
    s = unicodedata.normalize("NFC", s).lower()
    return " ".join(re.findall(r"\w+", s))


def tach_so(s):
    # 12,000 / 12.000 -> 12000; 1,5 -> 1.5
    s = re.sub(r"(?<=\d)[.,](?=\d{3}(?!\d))", "", s)
    return {x.replace(",", ".") for x in re.findall(r"\d+(?:[.,]\d+)?", s)}


def giong_nhau(a, b):
    """Hai tieu de co cung mot tin khong. Khac con so thi coi la khac tin."""
    if chuan(a) == chuan(b):
        return True
    sa, sb = tach_so(a), tach_so(b)
    if sa and sb and sa != sb:
        return False
    ta = {w for w in chuan(a).split() if not w.isdigit()}
    tb = {w for w in chuan(b).split() if not w.isdigit()}
    if min(len(ta), len(tb)) < 5:
        return False
    return len(ta & tb) / len(ta | tb) >= 0.65


def khoa_link(link):
    p = urlsplit(link)
    return p.netloc.lower().removeprefix("www.") + p.path.rstrip("/")


def co_tu(cac_tu, tieu_de):
    t = f" {chuan(tieu_de)} "
    return any(f" {k} " in t for k in cac_tu)


# ---------- Mang ----------
def tai(url, timeout=20):
    r = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (TinBDS RSS reader)"})
    with urllib.request.urlopen(r, timeout=timeout) as f:
        return f.read(5_000_000)


def telegram(token, lenh, timeout=20, cho=None, **du_lieu):
    if cho is not None:
        du_lieu["timeout"] = cho  # long polling
    r = urllib.request.Request(f"{API}/bot{token}/{lenh}", data=json.dumps(du_lieu).encode(),
                               headers={"Content-Type": "application/json"})
    for lan in range(4):
        try:
            with urllib.request.urlopen(r, timeout=timeout) as f:
                return json.load(f)["result"]
        except urllib.error.HTTPError as e:
            try:
                tra = json.load(e)
            except ValueError:
                tra = {}
            if e.code == 429 and lan < 3:
                time.sleep(tra.get("parameters", {}).get("retry_after", 5) + 1)
                continue
            raise LoiTelegram(e.code, tra.get("description", "không rõ")) from None


def doc_rss(du_lieu, ten, url, bay_gio):
    goc = ET.fromstring(du_lieu.lstrip(b"\xef\xbb\xbf \r\n\t"))
    mien = (urlsplit(url).hostname or "").removeprefix("www.")
    tin = []
    for it in goc.iter("item"):
        tieu_de = " ".join(html.unescape(it.findtext("title") or "").split())
        link = (it.findtext("link") or "").strip()
        host = (urlsplit(link).hostname or "").removeprefix("www.")
        if not tieu_de or not (host == mien or host.endswith("." + mien)):
            continue
        try:
            luc = parsedate_to_datetime(it.findtext("pubDate").strip())
        except (AttributeError, TypeError, ValueError, IndexError):
            continue
        luc = luc.replace(tzinfo=VN) if luc.tzinfo is None else luc.astimezone(VN)
        tin.append({"ten": ten, "tieu_de": tieu_de[:250], "luc": min(luc, bay_gio),
                    "link": re.sub(r"^http://", "https://", link)})
    if not tin:
        raise ValueError("RSS không có tin nào")
    return tin


# ---------- Bot ----------
class Bot:
    def __init__(self):
        self.ch = CauHinh()
        DU_LIEU.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(DU_LIEU / "tin.db")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS tin(khoa TEXT PRIMARY KEY, tieu_de TEXT, ten TEXT, link TEXT, luc REAL, da_gui INT, ghi REAL);
            CREATE TABLE IF NOT EXISTS nho(k TEXT PRIMARY KEY, v TEXT);""")
        self.token = self.chu = None
        self.loi = {}
        self.lan_quet = None

    def nho(self, k, v=None):
        if v is None:
            r = self.db.execute("SELECT v FROM nho WHERE k=?", (k,)).fetchone()
            return r and r[0]
        with self.db:
            self.db.execute("REPLACE INTO nho VALUES(?,?)", (k, str(v)))

    def gui(self, noi, chu):
        telegram(self.token, "sendMessage", chat_id=noi, text=chu, parse_mode="HTML",
                 link_preview_options={"is_disabled": True})

    # --- Cai dat lan dau ---
    def cai_dat(self):
        f = DU_LIEU / "token.txt"
        while True:
            token = f.read_text(encoding="utf-8-sig").strip() if f.exists() else ""
            if not token:
                print("\nDán token lấy từ @BotFather vào đây rồi bấm Enter")
                print("(chuột phải để dán; token chỉ lưu trên máy này):")
                token = input("> ").strip()
            if not re.fullmatch(r"\d+:[\w-]+", token):
                print("Token không đúng dạng. Ví dụ dạng đúng: 123456789:AAExxxxxxxx")
                f.unlink(missing_ok=True)
                continue
            try:
                toi = telegram(token, "getMe")
            except LoiTelegram as e:
                if e.ma not in (401, 404):
                    raise
                print("Telegram không nhận token này, dán lại nhé.")
                f.unlink(missing_ok=True)
                continue
            break
        f.write_text(token, encoding="utf-8")
        self.token = token
        if self.nho("bot") != str(toi["id"]):  # doi sang bot khac thi ghep lai
            with self.db:
                self.db.execute("DELETE FROM nho")
            self.nho("bot", toi["id"])
        log(f"Đã kết nối bot @{toi['username']}")
        self.chu = self.nho("chu")
        if not self.chu:
            print(f"\nMở Telegram, vào https://t.me/{toi['username']} và bấm START (hoặc gửi /start). Đang chờ...")
        while not self.chu:
            for m in self.nhan_tin():
                if m["chat"]["type"] != "private":
                    continue
                n = m["from"]
                ten = f"{n.get('first_name', '')} {n.get('last_name', '')}".strip()
                tl = input(f"Có tin nhắn từ: {ten} (@{n.get('username', 'không có')}). Đây là bạn? [y/n] ")
                if tl.strip().lower() in ("y", "yes", "c", "co", "có"):
                    self.chu = str(m["chat"]["id"])
                    self.nho("chu", self.chu)
                    self.gui(self.chu, "✅ Bot đã sẵn sàng.\n/tin – quét tin ngay\n/trangthai – xem bot còn sống không")
                    break

    def nhan_tin(self, cho=25):
        kq = telegram(self.token, "getUpdates", timeout=cho + 15, offset=int(self.nho("offset") or 0),
                      allowed_updates=["message"], cho=cho)
        if kq:
            self.nho("offset", kq[-1]["update_id"] + 1)
        return [u["message"] for u in kq if "message" in u]

    # --- Quet tin ---
    def quet(self):
        bay_gio = datetime.now(VN)
        self.lan_quet = bay_gio
        tat_ca = []
        for ten, url in self.ch.nguon:
            try:
                tat_ca += doc_rss(tai(url), ten, url, bay_gio)
                if self.loi.pop(url, 0) >= LOI_LIEN_TIEP:
                    self.gui(self.chu, f"✅ Nguồn {html.escape(ten)} đã chạy lại.")
            except LoiTelegram:
                raise
            except Exception as e:
                self.loi[url] = self.loi.get(url, 0) + 1
                log(f"Lỗi nguồn {ten} (lần {self.loi[url]}): {e}")
                if self.loi[url] == LOI_LIEN_TIEP:
                    self.gui(self.chu, f"⚠️ Nguồn {html.escape(ten)} lỗi {LOI_LIEN_TIEP} lượt liên tiếp:\n{html.escape(url)}")

        lan_dau = not self.db.execute("SELECT 1 FROM tin LIMIT 1").fetchone()
        moc = bay_gio - timedelta(hours=self.ch.tuoi_toi_da)
        cu = [r[0] for r in self.db.execute("SELECT tieu_de FROM tin WHERE ghi>?", (time.time() - 3 * 86400,))]
        moi, bo, khoa_lo = [], [], set()
        for t in sorted(tat_ca, key=lambda t: t["luc"]):
            k = t["khoa"] = khoa_link(t["link"])
            if t["luc"] < moc or k in khoa_lo or self.db.execute("SELECT 1 FROM tin WHERE khoa=?", (k,)).fetchone():
                continue
            khoa_lo.add(k)
            if (self.ch.chi_lay and not co_tu(self.ch.chi_lay, t["tieu_de"])) or co_tu(self.ch.loai_bo, t["tieu_de"]):
                continue
            if any(giong_nhau(t["tieu_de"], x) for x in cu):
                bo.append(t)
                continue
            cu.append(t["tieu_de"])
            moi.append(t)
        self.luu(bo, 0)
        if lan_dau and len(moi) > self.ch.toi_da:  # lan dau chi gui tin moi nhat, khong xa ca loat
            self.luu(moi[:-self.ch.toi_da], 0)
            moi = moi[-self.ch.toi_da:]
        for i in range(0, len(moi), self.ch.toi_da):
            nhom = moi[i:i + self.ch.toi_da]
            self.gui(self.ch.noi_nhan or self.chu, self.soan(nhom, "TIN BẤT ĐỘNG SẢN"))
            self.luu(nhom, 1)  # chi danh dau sau khi gui thanh cong
            time.sleep(1)
        with self.db:
            self.db.execute("DELETE FROM tin WHERE ghi<?", (time.time() - 30 * 86400,))
        log(f"Quét xong: {len(tat_ca)} tin trong RSS, gửi {len(moi)} tin mới, bỏ {len(bo)} tin trùng nội dung")
        return len(moi)

    def luu(self, ds, da_gui):
        with self.db:
            self.db.executemany("INSERT OR IGNORE INTO tin VALUES(?,?,?,?,?,?,?)", [
                (t["khoa"], t["tieu_de"], t["ten"], t["link"], t["luc"].timestamp(), da_gui, time.time()) for t in ds])

    @staticmethod
    def soan(ds, dau_de):
        nay = datetime.now(VN)
        dong = [f"🏠 <b>{dau_de}</b> · {nay:%H:%M %d/%m}"]
        for t in reversed(ds):
            gio = f"{t['luc']:%H:%M}" if t["luc"].date() == nay.date() else f"{t['luc']:%H:%M %d/%m}"
            dong.append(f"• {html.escape(t['tieu_de'])}\n<i>{html.escape(t['ten'])}, {gio}</i> · "
                        f"<a href=\"{html.escape(t['link'])}\">Xem</a>")
        return "\n\n".join(dong)

    # --- Lenh tu Telegram ---
    def tra_loi(self, m, tuoi=300):
        if str(m["chat"]["id"]) != self.chu or time.time() - m["date"] > tuoi:
            return  # nguoi la, hoac lenh cu tu luc bot tat
        lenh = (m.get("text") or "").split()
        lenh = lenh[0].split("@")[0].lower() if lenh else ""
        if lenh == "/tin":
            if self.quet() == 0:
                r = self.db.execute("SELECT tieu_de,ten,link,luc FROM tin WHERE da_gui=1 ORDER BY luc DESC LIMIT 5").fetchall()
                ds = [{"tieu_de": a, "ten": b, "link": c, "luc": datetime.fromtimestamp(d, VN)} for a, b, c, d in reversed(r)]
                self.gui(self.chu, self.soan(ds, "CHƯA CÓ TIN MỚI – 5 tin gần nhất") if ds else "Chưa có tin nào.")
            elif self.ch.noi_nhan:
                self.gui(self.chu, "✅ Đã gửi tin mới.")
        elif lenh == "/trangthai":
            hong = sorted({t for t, u in self.ch.nguon if u in self.loi})
            quet = f"{self.lan_quet:%H:%M %d/%m}" if self.lan_quet else "chưa quét"
            self.gui(self.chu, f"🟢 Bot đang chạy\nQuét gần nhất: {quet}\nNguồn đang lỗi: {html.escape(', '.join(hong)) or 'không có'}")
        elif lenh in ("/start", "/help"):
            self.gui(self.chu, "/tin – quét tin ngay\n/trangthai – xem bot còn sống không")

    # --- Chay mot luot roi thoat (dung tren GitHub Actions) ---
    def mot_luot(self):
        self.token, self.chu = os.environ["TELEGRAM_TOKEN"].strip(), os.environ["CHAT_ID"].strip()
        if FILE_NHO.exists():
            cu = json.loads(FILE_NHO.read_text(encoding="utf-8"))
            self.loi = cu["loi"]
            with self.db:
                self.db.executemany("INSERT OR IGNORE INTO tin VALUES(?,?,?,?,?,?,?)", cu["tin"])
        try:
            so_tin = 0
            if not self.ch.dang_nghi(datetime.now(VN)):
                so_tin = self.quet()
            try:
                for m in self.nhan_tin(cho=0):
                    if so_tin and (m.get("text") or "").startswith("/tin"):
                        continue  # vua gui tin moi xong
                    self.tra_loi(m, tuoi=7200)
                self.nhan_tin(cho=0)  # bao Telegram la da doc
            except LoiTelegram as e:
                if e.ma != 409:  # 409: bot tren may tinh dang mo
                    raise
                log("Bot đang mở ở nơi khác, bỏ qua phần đọc lệnh.")
        finally:
            self.xuat_nho()

    def xuat_nho(self):
        tin = self.db.execute("SELECT * FROM tin WHERE ghi>? ORDER BY ghi, khoa", (time.time() - 7 * 86400,)).fetchall()
        dong = ",\n".join(json.dumps(t, ensure_ascii=False) for t in tin)
        FILE_NHO.write_text('{"loi": %s,\n"tin": [\n%s\n]}\n' % (json.dumps(self.loi), dong), encoding="utf-8")

    def chay(self):
        while True:
            try:
                self.cai_dat()
                break
            except (OSError, LoiTelegram) as e:
                if not (DU_LIEU / "token.txt").exists():
                    raise
                log(f"Chưa kết nối được Telegram (máy mới mở, chưa có mạng?), thử lại sau 30 giây: {e}")
                time.sleep(30)
        log(f"Bot đang chạy, quét mỗi {self.ch.chu_ky} phút. Đóng cửa sổ này là bot dừng.")
        ke_tiep = 0
        while True:
            try:
                if time.time() >= ke_tiep:
                    ke_tiep = time.time() + self.ch.chu_ky * 60
                    if not self.ch.dang_nghi(datetime.now(VN)):
                        self.quet()
                for m in self.nhan_tin():
                    self.tra_loi(m)
            except LoiTelegram as e:
                log(e)
                if e.ma == 401:
                    sys.exit("Token đã bị thu hồi. Xóa file du_lieu/token.txt rồi chạy lại.")
                if e.ma == 409:
                    log("Có thể bot đang mở ở một cửa sổ khác. Chỉ mở một cửa sổ thôi.")
                time.sleep(15)
            except Exception as e:  # chay lau ngay: loi vat khong duoc lam bot tat
                log(f"Lỗi, thử lại sau 15 giây: {type(e).__name__}: {e}")
                time.sleep(15)


def giu_khoa():
    """Chi cho mot bot chay cung luc. Windows tu nha khoa khi bot tat."""
    DU_LIEU.mkdir(parents=True, exist_ok=True)
    f = open(DU_LIEU / "dang_chay.lock", "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return None
    return f


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    if "--mot-luot" in sys.argv:
        Bot().mot_luot()
        sys.exit()
    khoa = giu_khoa()
    if not khoa:
        print("Bot đang chạy sẵn ở cửa sổ khác rồi, không cần mở thêm.")
        time.sleep(6)
        sys.exit()
    try:
        Bot().chay()
    except KeyboardInterrupt:
        print("Đã dừng bot.")
    except OSError as e:
        sys.exit(f"Không kết nối được Telegram: {e}\nMạng của bạn có thể đang chặn Telegram. Thử bật VPN hoặc đổi mạng rồi chạy lại.")
