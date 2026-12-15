# build_deck.py [zh|en|all]
# ESXi 9.1 bulk install with Lenovo XCC - customer deck (zh-TW + en).
# Base: official "Tech Tuesday - vSAN in VCF 9.1" template. The cover slide is the
# template's own cover (text replaced); section / content / closing slides use the
# template layouts by name, content pages get native shapes drawn on top.
import datetime as dt
import os
import re
import sys

from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

BASE = r"E:\9.1\ppt-build\vsan-tt\base.pptx"
HERE = os.path.dirname(os.path.abspath(__file__))

TXT, GREY, LIGHT, TINT, WHITE = "333333", "717074", "F2F2F2", "E8F0F4", "FFFFFF"
TEAL, OCEAN, SKY, GREEN, PLUM, GOLD, NAVY = "007B8C", "005C8A", "0098C7", "61A60E", "6C4B94", "F3BA16", "1B1D36"
CRIMSON, ORANGE = "A6192E", "E68C28"
JUMP, HOST = TEAL, PLUM          # colour = where a step runs (jump host / server)

LANG = "zh"


def T(zh, en):
    return zh if LANG == "zh" else en


def rgb(h):
    return RGBColor.from_string(h)


# ---------------------------------------------------------------- text helpers
def style_run(r, size=None, bold=False, color=None, font=None, italic=False):
    f = r.font
    if size:
        f.size = Pt(size)
    f.bold = bold
    if italic:
        f.italic = True
    if color:
        f.color.rgb = rgb(color)
    latin = font or "Arial"
    f.name = latin
    rPr = r._r.get_or_add_rPr()
    for tag, face in (("a:ea", "Microsoft JhengHei"), ("a:cs", latin)):
        el = rPr.find(qn(tag))
        if el is None:
            el = etree.SubElement(rPr, qn(tag))
        el.set("typeface", face)


def set_bullet(p, color, indent=0.2, char="\u2022"):
    pPr = p._p.get_or_add_pPr()
    pPr.set("marL", str(Inches(indent)))
    pPr.set("indent", str(-Inches(indent)))
    for tag in ("a:buClr", "a:buFont", "a:buNone", "a:buChar", "a:buAutoNum"):
        for e in pPr.findall(qn(tag)):
            pPr.remove(e)
    clr = etree.SubElement(pPr, qn("a:buClr"))
    etree.SubElement(clr, qn("a:srgbClr")).set("val", color)
    etree.SubElement(pPr, qn("a:buFont")).set("typeface", "Arial")
    etree.SubElement(pPr, qn("a:buChar")).set("char", char)


def fill_tf(tf, paras, size=12, color=TXT, bold=False, align=PP_ALIGN.LEFT, font=None,
            bullet=None, space_after=3, bcolor=None, line=None):
    """paras: str or (str, {opts}); '**x**' marks bold segments; bullet = bullet colour."""
    tf.word_wrap = True
    first = True
    for spec in paras:
        text, o = (spec, {}) if isinstance(spec, str) else spec
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        p.alignment = o.get("align", align)
        p.space_after = Pt(o.get("space_after", space_after))
        if o.get("space_before"):
            p.space_before = Pt(o["space_before"])
        if line or o.get("line"):
            p.line_spacing = o.get("line", line)
        for k, seg in enumerate(text.split("**")):
            if not seg:
                continue
            r = p.add_run()
            r.text = seg
            hot = k % 2 == 1
            c = o.get("color", color)
            if hot and (o.get("bcolor") or bcolor):
                c = o.get("bcolor") or bcolor
            style_run(r, o.get("size", size), o.get("bold", bold) or hot, c, o.get("font", font),
                      o.get("italic", False))
        bu = o.get("bullet", bullet)
        if bu:
            set_bullet(p, bu, o.get("indent", 0.2))


def no_shadow(s):
    try:
        s.shadow.inherit = False
    except Exception:
        pass


def box(sl, x, y, w, h, paras=None, fill=None, line=None, shape=MSO_SHAPE.ROUNDED_RECTANGLE,
        radius=0.08, size=12, color=TXT, bold=False, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE,
        margin=0.08, line_w=0.75, dash=False, **kw):
    s = sl.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
    if shape == MSO_SHAPE.ROUNDED_RECTANGLE:
        s.adjustments[0] = min(0.5, radius / max(0.01, min(w, h)))
    no_shadow(s)
    if fill:
        s.fill.solid()
        s.fill.fore_color.rgb = rgb(fill)
    else:
        s.fill.background()
    if line:
        s.line.color.rgb = rgb(line)
        s.line.width = Pt(line_w)
        if dash:
            ln = s.line._get_or_add_ln()
            etree.SubElement(ln, qn("a:prstDash")).set("val", "dash")
    else:
        s.line.fill.background()
    tf = s.text_frame
    tf.margin_left = tf.margin_right = Inches(margin)
    tf.margin_top = tf.margin_bottom = Inches(margin * 0.6)
    tf.vertical_anchor = anchor
    if paras:
        fill_tf(tf, paras, size=size, color=color, bold=bold, align=align, **kw)
    return s


def text(sl, x, y, w, h, paras, size=12, color=TXT, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP, **kw):
    tb = sl.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.margin_left = tf.margin_right = Inches(0.02)
    tf.margin_top = tf.margin_bottom = Inches(0.02)
    tf.vertical_anchor = anchor
    fill_tf(tf, paras, size=size, color=color, align=align, **kw)
    return tb


def line(sl, x1, y1, x2, y2, color=GREY, w=1.5, head=True, dash=False):
    c = sl.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    c.line.color.rgb = rgb(color)
    c.line.width = Pt(w)
    ln = c.line._get_or_add_ln()
    if dash:
        etree.SubElement(ln, qn("a:prstDash")).set("val", "dash")
    if head:
        t = etree.SubElement(ln, qn("a:tailEnd"))
        t.set("type", "triangle")
        t.set("w", "med")
        t.set("len", "med")
    return c


def path(sl, pts, color=GREY, w=1.5):
    """Polyline made of straight connectors; arrow head on the last segment."""
    for i in range(len(pts) - 1):
        line(sl, *pts[i], *pts[i + 1], color=color, w=w, head=(i == len(pts) - 2))


def table(sl, x, y, w, rows, col_w, row_h=0.42, size=11, head_fill=TEAL, hl=None, hl_fill=TINT,
          first_bold=True):
    nr, nc = len(rows), len(rows[0])
    gf = sl.shapes.add_table(nr, nc, Inches(x), Inches(y), Inches(w), Inches(row_h * nr))
    tbl = gf.table
    for i, cw in enumerate(col_w):
        tbl.columns[i].width = Inches(cw)
    for r in range(nr):
        tbl.rows[r].height = Inches(row_h)
        for c in range(nc):
            cell = tbl.cell(r, c)
            cell.margin_left = cell.margin_right = Inches(0.08)
            cell.margin_top = cell.margin_bottom = Inches(0.04)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            if r == 0:
                cell.fill.fore_color.rgb = rgb(head_fill)
            elif hl is not None and r in hl:
                cell.fill.fore_color.rgb = rgb(hl_fill)
            else:
                cell.fill.fore_color.rgb = rgb(WHITE if r % 2 else LIGHT)
            v = rows[r][c]
            paras = v if isinstance(v, list) else [v]
            cell.text_frame.paragraphs[0].text = ""
            fill_tf(cell.text_frame, paras, size=size,
                    color=WHITE if r == 0 else TXT,
                    bold=(r == 0) or (first_bold and c == 0), space_after=0)
    return gf


# ---------------------------------------------------------------- slide helpers
def layout(prs, name, master=0):
    for l in prs.slide_masters[master].slide_layouts:
        if l.name == name:
            return l
    raise KeyError(name)


def set_ph(sl, idx, paras, **kw):
    for ph in sl.placeholders:
        if ph.placeholder_format.idx == idx:
            tf = ph.text_frame
            for p in list(tf.paragraphs)[1:]:
                p._p.getparent().remove(p._p)
            tf.paragraphs[0].text = ""
            for r in list(tf.paragraphs[0].runs):
                r._r.getparent().remove(r._r)
            if isinstance(paras, str):
                paras = [paras]
            tf.word_wrap = True
            first = True
            for t in paras:
                p = tf.paragraphs[0] if first else tf.add_paragraph()
                first = False
                r = p.add_run()
                r.text = t
                # keep the layout's own fonts / size / colour; only add the CJK font
                etree.SubElement(r._r.get_or_add_rPr(), qn("a:ea")).set("typeface", "Microsoft JhengHei")
                if kw.get("size"):
                    r.font.size = Pt(kw["size"])
            return ph
    raise KeyError(idx)


def content(prs, title, subtitle, accent):
    sl = prs.slides.add_slide(layout(prs, "Title and Subtitle"))
    set_ph(sl, 0, title)
    set_ph(sl, 10, subtitle)
    box(sl, 0.65, 1.27, 0.9, 0.05, fill=accent, shape=MSO_SHAPE.RECTANGLE)
    return sl


def section(prs, name, title, subtitle):
    sl = prs.slides.add_slide(layout(prs, name))
    set_ph(sl, 0, title)
    set_ph(sl, 10, subtitle)
    return sl


def stack(sl, x, y, w, h, color):
    """Two offset outlines behind a box = 'many of these'."""
    for d in (0.16, 0.08):
        box(sl, x + d, y - d, w, h, fill=WHITE, line=color, line_w=0.75)


def check(sl, x, y, color=GREEN, size=0.26):
    box(sl, x, y, size, size, [("\u2713", {"bold": True})], fill=color, shape=MSO_SHAPE.OVAL,
        size=11, color=WHITE, margin=0)


# ---------------------------------------------------------------- slides
def s_cover(prs):
    sl = prs.slides[0]
    set_ph(sl, 0, [T("ESXi 9.1 大量安裝", "ESXi 9.1 Bulk Installation"),
                   T("一顆 ISO 裝完整批主機", "One ISO for Every Host")], size=30)
    set_ph(sl, 10, T("Lenovo ThinkSystem + XCC 虛擬媒體，裝完直接接 VCF 9.1",
                     "Lenovo ThinkSystem + XCC virtual media, VCF 9.1-ready on first boot"), size=18)
    set_ph(sl, 11, T("VCF 技術團隊", "VCF Technical Team"))
    set_ph(sl, 12, "Broadcom")
    set_ph(sl, 14, T("2026 年 12 月", "December 2026"))


def s_overview(prs):
    sl = content(prs, T("總覽：一顆 ISO 裝完整批 ESXi", "At a glance: one ISO installs the whole fleet"),
                 T("三個重點，對應後面三個章節", "Three parts, one per section"), PLUM)
    cards = [
        (PLUM, T("挑戰與做法", "Challenge and approach"), [
            T("逐台手動裝又慢又容易錯", "Host-by-host installs are slow and error-prone"),
            T("VCF 對每台主機的設定要求很嚴格", "VCF checks every host's settings strictly"),
            T("改用共用 kickstart ISO + XCC 虛擬媒體，不用另架 PXE",
              "Shared kickstart ISO + XCC virtual media, no PXE server needed")]),
        (TEAL, T("運作方式與執行", "How it works and how to run it"), [
            T("主機開機時用序號（或 MAC）比對清單", "Each host matches its serial (or MAC) to the host list"),
            T("firstboot 自動做完 VCF 前置設定", "First boot applies the VCF prerequisites"),
            T("Python 工具在跳板機批次執行；XCC 從 web server 抓 ISO", "Python tools run in batch from a jump host; XCC pulls the ISO from a web server")]),
        (GREEN, T("驗證與上線", "Verify and go live"), [
            T("逐台檢查 DNS、憑證、NTP、SSH、VLAN", "Check DNS, certificate, NTP, SSH and VLAN per host"),
            T("Lab 實測一台約 3 分鐘", "About 3 minutes per host in the lab"),
            T("先確認授權與開機碟，試裝一台再整批", "Confirm licence and boot disk, pilot one host first")]),
    ]
    for i, (c, head, items) in enumerate(cards):
        x = 0.65 + i * 4.1
        box(sl, x, 1.6, 3.85, 0.85, [("%d  %s" % (i + 1, head), {})], fill=c, size=16, color=WHITE,
            bold=True, radius=0.06)
        box(sl, x, 2.55, 3.85, 3.95, [(t, {}) for t in items], fill=LIGHT, size=14, align=PP_ALIGN.LEFT,
            anchor=MSO_ANCHOR.TOP, margin=0.22, bullet=c, space_after=12)


def s_challenge(prs):
    sl = content(prs, T("逐台手動安裝，又慢又容易出錯", "Installing hosts one by one is slow and error-prone"),
                 T("大量部署 ESXi 的常見問題", "Common problems when deploying ESXi at scale"), PLUM)
    pains = [
        (T("逐台手動輸入", "Manual input on every host"),
         T("每台掛 ISO、看 console，手動填 IP、hostname、VLAN", "Mount the ISO, watch the console, type IP, hostname and VLAN")),
        (T("一台打錯就卡住", "One typo blocks the project"),
         T("VCF bring-up / commission 會檢查 DNS、NTP、憑證，任一台不符就失敗",
           "VCF bring-up / commission validates DNS, NTP and certificates; one bad host fails it")),
        (T("裝完還有一輪設定", "Another round after install"),
         T("逐台開 SSH、設 NTP、重新產生憑證", "Enable SSH, set NTP and regenerate certificates host by host")),
        (T("PXE 要額外架設", "PXE needs extra infrastructure"),
         T("DHCP、TFTP / HTTP server，跨 VLAN 還要 DHCP relay", "DHCP and TFTP / HTTP servers, plus DHCP relay across VLANs")),
    ]
    for i, (h, d) in enumerate(pains):
        y = 1.6 + i * 1.22
        box(sl, 0.65, y, 6.7, 1.05, fill=LIGHT, shape=MSO_SHAPE.RECTANGLE)
        box(sl, 0.65, y, 0.08, 1.05, fill=CRIMSON, shape=MSO_SHAPE.RECTANGLE)
        text(sl, 0.95, y + 0.12, 6.25, 0.85, [(h, {"bold": True, "size": 14, "space_after": 4}), (d, {"size": 12})])
    box(sl, 7.75, 1.6, 4.95, 0.7, [T("VCF 9.1 對每台主機的要求", "What VCF 9.1 expects from every host")],
        fill=TEAL, size=14, color=WHITE, bold=True, radius=0.06)
    reqs = [T("FQDN 與 DNS 正反解一致", "FQDN with matching forward and reverse DNS"),
            T("靜態管理 IP，VLAN 正確", "Static management IP on the right VLAN"),
            T("NTP 設定並同步", "NTP configured and in sync"),
            T("SSH 已啟用", "SSH enabled"),
            T("憑證 CN / SAN = FQDN", "Certificate CN / SAN = FQDN"),
            T("ESXi build 對上 VCF BOM", "ESXi build matches the VCF BOM")]
    box(sl, 7.75, 2.4, 4.95, 4.1, fill=WHITE, line="BFBFBF", radius=0.06)
    for i, r in enumerate(reqs):
        y = 2.65 + i * 0.62
        check(sl, 8.0, y)
        text(sl, 8.42, y - 0.03, 4.15, 0.4, [r], size=13, anchor=MSO_ANCHOR.MIDDLE)


def s_compare(prs):
    sl = content(prs, T("四種做法比較", "Comparing the options"),
                 T("本方案沿用 ESXi 原生 kickstart，不需要額外的部署伺服器",
                   "This approach uses native ESXi kickstart and needs no extra deployment server"), PLUM)
    rows = [
        [T("做法", "Approach"), T("需要的基礎設施", "Infrastructure needed"), T("每台人工", "Per-host effort"),
         T("評估", "Assessment")],
        [T("手動掛 ISO 逐台安裝", "Manual ISO install"), T("無", "None"), T("高", "High"),
         T("少量主機可行，數量一多容易出錯", "Fine for a few hosts; error-prone at scale")],
        ["PXE + kickstart", T("DHCP、TFTP / HTTP server（通常要另架 Linux）", "DHCP, TFTP / HTTP server (usually a new Linux VM)"),
         T("低", "Low"),
         T("適合已有 PXE 的環境；安裝程式抓 ks 時不帶 MAC，要搭 iPXE 才能每台給不同設定（KB 440457）",
           "Good if PXE already exists; the installer does not send the MAC when fetching ks, so per-host settings need iPXE (KB 440457)")],
        ["Auto Deploy / Host Profiles", T("vCenter Auto Deploy、DHCP、TFTP", "vCenter Auto Deploy, DHCP, TFTP"),
         T("低", "Low"), T("不建議：vSphere 9.0 起 deprecated", "Not recommended: deprecated since vSphere 9.0")],
        [T("XCC 虛擬媒體 + 共用 ks ISO（本方案）", "XCC virtual media + shared ks ISO (this approach)"),
         T("web server（支援 Range）、XCC 授權", "Web server with Range support, XCC licence"), T("低", "Low"),
         T("不用 DHCP / PXE；一顆 ISO 適用所有主機；清單外主機不會被安裝",
           "No DHCP / PXE; one ISO for all hosts; hosts not on the list are never installed")],
    ]
    table(sl, 0.65, 1.6, 12.05, rows, [2.85, 3.1, 1.3, 4.8], row_h=0.92, size=12, head_fill=PLUM, hl=[4])
    box(sl, 0.55, 1.6 + 0.92 * 4, 0.07, 0.92, fill=GREEN, shape=MSO_SHAPE.RECTANGLE)


def s_approach(prs):
    sl = content(prs, T("一顆 ISO，每台主機自己認出設定", "One ISO; every host finds its own settings"),
                 T("共用 kickstart ISO + XCC Redfish 虛擬媒體", "Shared kickstart ISO + XCC Redfish virtual media"), PLUM)
    ins = [("hosts.csv", T("主機清單：FQDN、IP、序號", "Host list: FQDN, IP, serial")),
           ("site.json", T("共用設定：DNS、NTP、VLAN", "Shared: DNS, NTP, VLAN")),
           ("ESXi ISO", T("Lenovo custom image", "Lenovo custom image"))]
    for i, (h, d) in enumerate(ins):
        y = 1.6 + i * 0.68
        box(sl, 0.65, y, 3.0, 0.58, [(h, {"bold": True, "color": JUMP, "size": 12, "space_after": 0}),
                                      (d, {"size": 10})], fill=WHITE, line=GREY, radius=0.05)
        line(sl, 3.65, y + 0.29, 4.28, y + 0.29)
    box(sl, 4.3, 1.6, 2.35, 1.94, [("build_ks_iso.py", {"bold": True}), (T("產生共用 ISO", "builds the shared ISO"), {"size": 11})],
        fill=JUMP, color=WHITE, size=13)
    line(sl, 6.65, 2.57, 7.08, 2.57)
    box(sl, 7.1, 2.1, 2.45, 0.95, [(T("共用 ISO", "Shared ISO"), {"bold": True}),
                                    (T("內含所有主機的 KS.CFG", "KS.CFG for all hosts inside"), {"size": 11})],
        fill=WHITE, line=JUMP, line_w=1.5, color=JUMP, size=13)
    line(sl, 9.55, 2.57, 9.98, 2.57)
    box(sl, 10.0, 2.1, 2.7, 0.95, [(T("web server", "Web server"), {"bold": True}),
                                    (T("HTTP（Range）提供 ISO", "serves the ISO (HTTP Range)"), {"size": 11})],
        fill=JUMP, color=WHITE, size=13)
    line(sl, 11.27, 3.05, 11.27, 3.75)
    stack(sl, 10.0, 3.95, 2.5, 0.95, SKY)
    box(sl, 10.0, 3.95, 2.5, 0.95, [("XCC \u00d7 N", {"bold": True}), (T("Redfish 掛載、開機", "Redfish mount + boot"), {"size": 11})],
        fill=SKY, color=WHITE, size=13)
    line(sl, 10.0, 4.42, 9.6, 4.42)
    stack(sl, 7.1, 3.95, 2.3, 0.95, HOST)
    box(sl, 7.1, 3.95, 2.3, 0.95, [(T("ESXi 主機 \u00d7 N", "ESXi hosts \u00d7 N"), {"bold": True}),
                                    (T("用序號認出自己", "match by serial"), {"size": 11})],
        fill=HOST, color=WHITE, size=13)
    line(sl, 7.1, 4.42, 6.67, 4.42)
    box(sl, 4.3, 3.95, 2.35, 0.95, [(T("接 VCF 9.1", "Into VCF 9.1"), {"bold": True}),
                                     ("bring-up / commission", {"size": 11})], fill=LIGHT, line=GREY, size=13)
    gains = [T("不用 DHCP / PXE server", "No DHCP / PXE server"),
             T("清單外的主機不會被安裝", "Hosts not on the list are never installed"),
             T("裝完即符合 VCF 前置條件", "VCF prerequisites done at first boot")]
    for i, g in enumerate(gains):
        x = 0.65 + i * 4.1
        box(sl, x, 5.4, 3.85, 0.95, fill=TINT, radius=0.06)
        check(sl, x + 0.25, 5.745)
        text(sl, x + 0.68, 5.43, 3.05, 0.9, [g], size=13, bold=True, anchor=MSO_ANCHOR.MIDDLE)


def s_match(prs):
    sl = content(prs, T("主機開機時，自己找到自己的設定", "At boot, each host finds its own settings"),
                 T("%pre：用序號或 MAC 比對 ISO 內建的主機清單", "%pre: match the serial or MAC against the host list inside the ISO"), TEAL)
    steps = [(T("從 ISO 開機，載入 KS.CFG", "Boot from the ISO, load KS.CFG"), None),
             (T("讀序號", "Read the serial number"), "localcli hardware platform get"),
             (T("讀網卡 MAC", "Read the NIC MACs"), "localcli network nic list")]
    for i, (h, cmd) in enumerate(steps):
        y = 1.55 + i * 0.9
        paras = [(h, {"bold": True, "space_after": 0})]
        if cmd:
            paras.append((cmd, {"font": "Consolas", "size": 10}))
        box(sl, 0.65, y, 4.6, 0.7, paras, fill=HOST, color=WHITE, size=13)
        line(sl, 2.95, y + 0.7, 2.95, y + 0.88)
    box(sl, 0.65, 4.25, 4.6, 1.0, [T("序號或 MAC 在清單裡？", "Serial or MAC on the list?")], shape=MSO_SHAPE.DIAMOND,
        fill=WHITE, line=HOST, line_w=1.5, color=HOST, bold=True, size=13)
    line(sl, 2.95, 5.25, 2.95, 5.6)
    text(sl, 3.05, 5.27, 0.8, 0.3, [T("是", "Yes")], size=11, bold=True, color=GREEN)
    box(sl, 0.65, 5.62, 4.6, 0.95, [(T("寫入 IP、hostname、VLAN 與 install", "Write IP, hostname, VLAN and install"), {"bold": True, "space_after": 0}),
                                     (T("→ 自動安裝", "\u2192 install runs unattended"), {"size": 11})],
        fill=WHITE, line=GREEN, line_w=1.5, size=12)
    line(sl, 5.25, 4.75, 5.75, 4.75)
    text(sl, 5.3, 4.42, 0.5, 0.3, [T("否", "No")], size=11, bold=True, color=CRIMSON)
    box(sl, 5.77, 4.25, 2.3, 1.0, [(T("不寫 install", "No install line"), {"bold": True, "space_after": 0}),
                                    (T("安裝停止，畫面顯示序號與 MAC，不動磁碟", "Installer stops, shows serial + MAC, disks untouched"), {"size": 10})],
        fill=WHITE, line=CRIMSON, line_w=1.5, size=12)
    box(sl, 8.5, 1.55, 4.2, 0.55, [T("為什麼用「不給 install」來擋？", "Why block with a missing install line?")],
        fill=GOLD, color=NAVY, bold=True, size=13, radius=0.05)
    text(sl, 8.6, 2.2, 4.05, 2.3, [
        T("ESXi 9.1 安裝程式遇到不認得的 kickstart 指令只會跳警告，然後改用 DHCP 繼續安裝。",
          "The ESXi 9.1 installer only warns about unknown kickstart commands and keeps installing with DHCP."),
        T("只有缺少 install 指令時才會真的停下來，所以清單外的主機一律不給 install。",
          "It stops only when the install command is missing, so hosts not on the list never get one.")],
        size=12, bullet=GOLD, space_after=8)
    box(sl, 8.5, 3.85, 4.2, 0.5, [T("其他實測發現", "Other findings")], fill=TEAL, color=WHITE, bold=True, size=13, radius=0.05)
    text(sl, 8.6, 4.45, 4.05, 1.5, [
        T("安裝環境沒有 tr 指令，字串處理改用 awk", "No tr in the installer environment; use awk"),
        T("%pre 產生的設定檔用 %include 帶進主段落", "%pre writes a file that the main section %includes"),
        T("序號讀不到時自動改用 MAC 比對", "Falls back to MAC when no serial is found")],
        size=12, bullet=TEAL, space_after=6)


def s_firstboot(prs):
    sl = content(prs, T("裝好就符合 VCF 前置條件", "Hosts come up VCF-ready"),
                 T("%firstboot 自動完成的設定（IP、hostname、VLAN 在安裝時就已設定）",
                   "Settings applied by %firstboot (IP, hostname and VLAN are set during install)"), TEAL)
    tiles = [
        ("NTP", T("設定 NTP 伺服器並啟用服務", "Set NTP servers and enable the service")),
        ("DNS", T("加入 site.json 的搜尋網域", "Add the search domains from site.json")),
        ("SSH", T("啟用並啟動 SSH，關閉 shell 警告", "Enable and start SSH, suppress the shell warning")),
        ("VM Network", T("跟管理網路使用同一個 VLAN", "Same VLAN as the management network")),
        (T("憑證", "Certificate"), T("重新產生，CN / SAN = FQDN", "Regenerated with CN / SAN = FQDN")),
        (T("存檔並重開", "Save and reboot"), T("備份設定後自動重開一次", "Back up the config and reboot once")),
    ]
    for i, (h, d) in enumerate(tiles):
        x = 0.65 + (i % 3) * 4.1
        y = 1.6 + (i // 3) * 2.05
        box(sl, x, y, 3.85, 1.85, fill=LIGHT, radius=0.06)
        box(sl, x + 0.25, y + 0.3, 0.55, 0.55, [str(i + 1)], fill=TEAL, shape=MSO_SHAPE.OVAL, color=WHITE,
            bold=True, size=16, margin=0)
        text(sl, x + 1.0, y + 0.28, 2.7, 0.5, [h], size=16, bold=True, color=TEAL, anchor=MSO_ANCHOR.MIDDLE)
        text(sl, x + 0.28, y + 1.0, 3.35, 0.75, [d], size=13)
    box(sl, 0.65, 5.85, 12.05, 0.6, [T("執行紀錄：/scratch/log/ksiso-firstboot.log（9.x 的 /var/log 是 ramdisk，重開就會清掉）",
                                       "Log: /scratch/log/ksiso-firstboot.log (/var/log is a ramdisk on 9.x and is cleared at reboot)")],
        fill=TINT, size=12, radius=0.05)


def s_xcc(prs):
    sl = content(prs, T("用 XCC 批次掛載 ISO 並開機", "Mount the ISO and boot through XCC in batch"),
                 T("xcc_redfish.py：標準 Redfish API，預設只顯示計畫", "xcc_redfish.py: standard Redfish API, plan-only by default"), TEAL)
    lanes = [(1.6, T("跳板機", "Jump host"), JUMP), (4.85, "XCC", SKY), (8.1, T("伺服器", "Server"), HOST)]
    for x, n, c in lanes:
        box(sl, x - 0.9, 1.55, 1.8, 0.55, [n], fill=c, color=WHITE, bold=True, size=13, radius=0.05)
        line(sl, x, 2.1, x, 6.55, color="BFBFBF", w=1, head=False, dash=True)
    msgs = [
        (0, 1, T("① 讀序號、MAC（inventory）", "\u2460 Read serial, MACs (inventory)"), False),
        (0, 1, T("② 掛 ISO 到虛擬光碟（InsertMedia）", "\u2461 Mount ISO as virtual CD (InsertMedia)"), False),
        (0, 1, T("③ 下次從光碟開機（Once / Cd）", "\u2462 Boot once from CD (Once / Cd)"), False),
        (0, 1, T("④ 重開機（Reset）", "\u2463 Restart (Reset)"), False),
        (1, 2, T("⑤ 從虛擬光碟開機、自動安裝", "\u2464 Boot from virtual CD, install"), True),
        (0, 1, T("⑥ 裝完退片（eject）", "\u2465 Eject after install"), False),
    ]
    for i, (a, b, label, hostside) in enumerate(msgs):
        y = 2.65 + i * 0.66
        xa, xb = lanes[a][0], lanes[b][0]
        line(sl, xa + 0.03, y, xb - 0.05, y, color=lanes[a][2], w=1.75)
        text(sl, min(xa, xb) + 0.1, y - 0.34, 3.1, 0.3, [label], size=11)
    box(sl, 9.45, 1.55, 3.25, 4.95, fill=LIGHT, radius=0.06)
    text(sl, 9.62, 1.75, 2.95, 4.6, [
        (T("預設 dry run，不加 --execute 只列出計畫", "Dry run by default; nothing changes without --execute"), {}),
        (T("--execute 會重開並重裝主機；序號對不上、已裝好、還掛著 ISO 的會跳過",
           "--execute restarts and reinstalls; a wrong serial, an installed host or an ISO still inserted is skipped"),
         {"bold": True, "color": CRIMSON}),
        (T("掛載前先檢查 ISO URL 是否支援 Range", "Checks that the ISO URL supports Range before mounting"), {}),
        (T("一次 8 台並行（--parallel）", "8 BMCs in parallel (--parallel)"), {}),
        (T("帳密用 BMC_USER / BMC_PASSWORD 環境變數", "Credentials from BMC_USER / BMC_PASSWORD"), {}),
        (T("自動挑 XCC 的遠端掛載插槽（EXT*）", "Picks the XCC remote-mount slot (EXT*)"), {}),
        (T("授權：XCC Enterprise / XCC2 Platinum / XCC3 Premier",
           "Licence: XCC Enterprise / XCC2 Platinum / XCC3 Premier"), {"bold": True, "color": CRIMSON}),
    ], size=12, bullet=TEAL, space_after=10)


def s_webserver(prs):
    sl = content(prs, T("ISO 是 XCC 自己去 web server 抓的", "XCC pulls the ISO from the web server itself"),
                 T("web server 只放一顆 ISO，但 BMC 網段要連得到，而且要支援 HTTP Range",
                   "One ISO on it, reachable from the BMC network, with HTTP Range support"), TEAL)
    WEB = OCEAN
    box(sl, 5.2, 1.5, 2.4, 0.7, [(T("跳板機", "Jump host"), {"bold": True, "space_after": 0}),
                                  ("xcc_redfish.py", {"size": 10, "font": "Consolas"})], fill=JUMP, color=WHITE, size=13)
    box(sl, 0.65, 3.05, 2.6, 0.95, [(T("web server", "Web server"), {"bold": True, "space_after": 0}),
                                     ("nginx / IIS / serve_iso.py", {"size": 10})], fill=WEB, color=WHITE, size=13)
    stack(sl, 5.2, 3.05, 2.4, 0.95, SKY)
    box(sl, 5.2, 3.05, 2.4, 0.95, [("XCC × N", {"bold": True, "space_after": 0}),
                                    (T("BMC 網段", "BMC network"), {"size": 10})], fill=SKY, color=WHITE, size=13)
    stack(sl, 9.95, 3.05, 2.6, 0.95, HOST)
    box(sl, 9.95, 3.05, 2.6, 0.95, [(T("伺服器 × N", "Servers × N"), {"bold": True, "space_after": 0}),
                                     (T("看到一台 USB 光碟", "sees a USB CD drive"), {"size": 10})], fill=HOST, color=WHITE, size=13)
    # 1 jump host -> XCC
    line(sl, 6.4, 2.2, 6.4, 2.86, color=JUMP, w=1.75)
    text(sl, 6.55, 2.22, 3.3, 0.6, [("①  Redfish  HTTPS 443", {"bold": True, "space_after": 0}),
                                     (T("掛哪個 URL、一次性光碟開機、重開", "which URL, boot once from CD, restart"), {"size": 10})],
         size=11, color=JUMP)
    # 2 XCC -> web server (the one people forget)
    line(sl, 5.18, 3.52, 3.27, 3.52, color=SKY, w=2.5)
    text(sl, 3.32, 3.0, 1.85, 0.45, [T("②  HTTP（例 8080）", "②  HTTP (e.g. 8080)")], size=11, bold=True, color=OCEAN,
         align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.BOTTOM)
    text(sl, 3.32, 3.6, 1.85, 0.45, [T("分段讀 ISO", "reads it in pieces"), "Range → 206"], size=10,
         align=PP_ALIGN.CENTER, space_after=0)
    # 3 XCC -> server
    line(sl, 7.8, 3.52, 9.93, 3.52, color=SKY, w=1.75)
    text(sl, 7.85, 3.0, 2.05, 0.45, [T("③  內部 USB", "③  internal USB")], size=11, bold=True, color=HOST,
         align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.BOTTOM)
    text(sl, 7.85, 3.6, 2.05, 0.45, [T("從虛擬光碟開機", "boots from the virtual CD")], size=10, align=PP_ALIGN.CENTER)
    box(sl, 0.65, 4.3, 12.05, 0.5, [T("**防火牆要放行 BMC 網段 → web server**；主機的管理網不用連 web server，也不需要 DHCP / PXE",
                                       "**Open the firewall from the BMC network to the web server**; host management networks never "
                                       "talk to it, and no DHCP / PXE is needed")], fill=TINT, size=12, radius=0.05, bcolor=OCEAN)
    cards = [
        (GREEN, T("要支援 Range（206）", "Must support Range (206)"),
         [T("XCC 用 HTTPFS 分段讀 ISO；nginx、IIS、Apache 預設都支援",
            "XCC reads the ISO in pieces (HTTPFS); nginx, IIS and Apache do Range by default")]),
        (CRIMSON, T("別用 python -m http.server", "Not python -m http.server"),
         [T("它不理 Range，每次都回整個檔案（Python 3.14 也一樣）",
            "It ignores Range and always sends the whole file (still so in Python 3.14)")]),
        (TEAL, T("裝不了套件：serve_iso.py", "No packages? serve_iso.py"),
         [T("只用 Python 內建模組（3.6+）", "Standard library only (Python 3.6+)"),
          T("--allow 只開給 BMC 網段", "--allow limits clients to the BMC network")]),
        (SKY, T("掛載前先確認", "Check before mounting"),
         [("curl -r 0-1023 <URL>  → 206", {"font": "Consolas", "size": 10, "bold": True, "color": NAVY}),
          T("mount 時也會自動先檢查", "mount checks it first, too")]),
    ]
    for i, (c, head, body) in enumerate(cards):
        x = 0.65 + i * 3.08
        box(sl, x, 5.0, 2.89, 0.45, [head], fill=c, color=WHITE, bold=True, size=12, radius=0.05)
        box(sl, x, 5.5, 2.89, 1.05, [b if isinstance(b, tuple) else (b, {}) for b in body], fill=LIGHT, size=11,
            align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP, margin=0.14, radius=0.05, space_after=4)


def s_flow(prs):
    sl = content(prs, T("完整流程", "End-to-end flow"),
                 T("青色在跳板機執行，紫色由伺服器自動完成", "Teal runs on the jump host; plum happens on the server by itself"), SKY)
    lanes = [(1.5, 1.35, T("跳板機", "Jump host"), JUMP), (2.95, 2.45, T("伺服器", "Server"), HOST),
             (5.5, 1.3, T("跳板機", "Jump host"), JUMP)]
    for y, h, n, c in lanes:
        box(sl, 0.65, y, 12.05, h, fill=TINT if c == JUMP else "EFEBF4", shape=MSO_SHAPE.RECTANGLE)
        box(sl, 0.65, y, 0.9, h, [n], fill=c, color=WHITE, bold=True, size=12, shape=MSO_SHAPE.RECTANGLE, margin=0.04)
    X = [1.75, 3.98, 6.21, 8.44, 10.67]
    W = 1.95
    top = [(T("事前確認", "Pre-checks"), T("授權、開機碟、ISO", "licence, disk, ISO"), GREY),
           (T("讀序號和 MAC", "Read serial + MAC"), "inventory", JUMP),
           (T("產生共用 ISO", "Build shared ISO"), "build_ks_iso.py", JUMP),
           (T("ISO 放 web server", "Publish ISO"), T("HTTP，要回 206", "HTTP, answers 206"), JUMP),
           (T("掛載、開機", "Mount + boot"), "mount --execute", JUMP)]
    for i, (h, d, c) in enumerate(top):
        box(sl, X[i], 1.7, W, 0.95, [(h, {"bold": True, "space_after": 0}), (d, {"size": 10})], fill=c, color=WHITE, size=12)
        if i:
            line(sl, X[i - 1] + W, 2.17, X[i] - 0.02, 2.17)
    line(sl, X[4] + W / 2, 2.65, X[4] + W / 2, 3.13)
    mid = [(4, T("從 ISO 開機", "Boot from ISO"), T("載入 KS.CFG", "loads KS.CFG")),
           (3, T("比對清單", "Match the list"), T("序號 / MAC", "serial / MAC")),
           (2, T("自動安裝", "Install"), T("IP、hostname、VLAN", "IP, hostname, VLAN")),
           (1, "firstboot", T("NTP、SSH、憑證→重開", "NTP, SSH, cert \u2192 reboot"))]
    for k, (i, h, d) in enumerate(mid):
        box(sl, X[i], 3.15, W, 0.95, [(h, {"bold": True, "space_after": 0}), (d, {"size": 10})], fill=HOST, color=WHITE, size=12)
        if k:
            line(sl, X[mid[k - 1][0]], 3.62, X[i] + W + 0.02, 3.62)
    line(sl, X[3] + W / 2, 4.1, X[3] + W / 2, 4.43)
    text(sl, X[3] + W / 2 + 0.08, 4.1, 1.2, 0.3, [T("不在清單", "not listed")], size=10, color=CRIMSON, bold=True)
    box(sl, X[3], 4.45, W, 0.8, [(T("停止安裝", "Stop"), {"bold": True, "space_after": 0}),
                                 (T("顯示序號、不動磁碟", "show serial, no disk change"), {"size": 10})],
        fill=WHITE, line=CRIMSON, line_w=1.5, size=12)
    line(sl, X[1] + W / 2, 4.1, X[1] + W / 2, 5.83)
    box(sl, X[1], 5.85, W, 0.8, [(T("驗證、退片", "Verify + eject"), {"bold": True, "space_after": 0}),
                                 ("verify_hosts.py", {"size": 10})], fill=JUMP, color=WHITE, size=12)
    line(sl, X[1] + W, 6.25, X[2] - 0.02, 6.25)
    box(sl, X[2], 5.85, W, 0.8, [(T("接 VCF", "Into VCF"), {"bold": True, "space_after": 0}),
                                 ("bring-up / commission", {"size": 10})], fill=GREY, color=WHITE, size=12)


def s_commands(prs):
    sl = content(prs, T("八個步驟，全部在跳板機執行", "Eight steps, all from the jump host"),
                 T("build_ks_iso.py、xcc_redfish.py、verify_hosts.py；web server 可用 serve_iso.py",
                   "build_ks_iso.py, xcc_redfish.py, verify_hosts.py; serve_iso.py if you need a web server"), SKY)
    C = lambda s: (s, {"color": TEAL, "font": "Consolas", "size": 12, "space_before": 6})
    K = lambda s: (s, {"color": NAVY, "font": "Consolas", "size": 12, "bold": True})
    lines = [
        C(T("# 1  從 XCC 讀序號與 MAC（填 hosts.csv 用）", "# 1  Read serial numbers and MACs from XCC (for hosts.csv)")),
        K("python xcc_redfish.py inventory --bmc 192.0.2.11,192.0.2.12 --csv inventory.csv"),
        C(T("# 2  填好 hosts.csv 與 site.json（範本：hosts.example.csv、site.example.json）",
            "# 2  Fill in hosts.csv and site.json (templates: hosts.example.csv, site.example.json)")),
        C(T("# 3  產生共用 ISO（同時輸出 KS.CFG 供檢查）", "# 3  Build the shared ISO (KS.CFG is written too, for review)")),
        K("python build_ks_iso.py --iso <Lenovo ESXi ISO> --hosts hosts.csv --site site.json --out out"),
        C(T("# 4  ISO 放到 web server，先確認回 206：curl -r 0-1023 http://<web>/<iso>",
            "# 4  Put the ISO on the web server and check for 206: curl -r 0-1023 http://<web>/<iso>")),
        C(T("# 5  掛載＋開機：先試裝一台，再裝其餘的；先不加 --execute 看計畫，裝好的主機要列在 skipped",
            "# 5  Mount + boot: one trial host, then the rest; run without --execute first, installed hosts must show as skipped")),
        K("python xcc_redfish.py mount --hosts hosts.csv --bmc <BMC> --iso-url http://<web>/<iso> --execute"),
        K("python xcc_redfish.py mount --hosts hosts.csv --iso-url http://<web>/<iso> --execute"),
        C(T("# 6  等安裝與 firstboot 完成（POST 時間 + 約 3 分鐘）", "# 6  Wait for install + first boot (POST time + about 3 minutes)")),
        C(T("# 7  驗證（build 填 VCF BOM 的；VLAN 只填在 site.json 時加 --vlan <ID>）",
            "# 7  Verify (build from the VCF BOM; add --vlan <ID> if the VLAN is only in site.json)")),
        K("python verify_hosts.py --hosts hosts.csv --expect-build <build> --expect-ssh"),
        C(T("# 8  退片", "# 8  Eject the virtual media")),
        K("python xcc_redfish.py eject --hosts hosts.csv --execute"),
    ]
    box(sl, 0.65, 1.55, 12.05, 5.0, lines, fill=LIGHT, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP, margin=0.25,
        radius=0.05, space_after=0)


def s_inputs(prs):
    sl = content(prs, T("只要準備兩個輸入檔", "Only two input files"),
                 T("hosts.csv：每台主機一列；site.json：所有主機共用", "hosts.csv: one row per host; site.json: shared by all hosts"), SKY)
    text(sl, 0.65, 1.5, 6.6, 0.35, ["hosts.csv"], size=14, bold=True, color=SKY)
    rows = [[T("欄位", "Column"), T("說明", "Meaning")],
            ["hostname", T("FQDN，例如 esx01.example.com", "FQDN, e.g. esx01.example.com")],
            ["ip", T("管理 IP", "Management IP")],
            ["serial", T("伺服器序號（XCC inventory 讀得到）", "Server serial (from XCC inventory)")],
            ["mac", T("管理網卡 MAC；序號或 MAC 至少填一個", "Management NIC MAC; serial or MAC required")],
            ["netmask / gateway / vlan", T("不填就用 site.json 的值", "Defaults to site.json")],
            ["mgmt_nic", T("管理網卡，預設 vmnic0", "Management NIC, default vmnic0")],
            ["bmc_ip", T("XCC 的 IP，不可重複；掛載前會核對序號", "XCC address, unique; serial checked before mount")]]
    table(sl, 0.65, 1.9, 6.6, rows, [2.3, 4.3], row_h=0.55, size=12, head_fill=SKY)
    text(sl, 7.6, 1.5, 5.1, 0.35, ["site.json"], size=14, bold=True, color=SKY)
    rows = [[T("欄位", "Key"), T("說明", "Meaning")],
            ["dns_servers / dns_search", T("DNS 伺服器與搜尋網域", "DNS servers and search domains")],
            ["ntp_servers", T("NTP 伺服器", "NTP servers")],
            ["netmask / gateway / vlan", T("預設網路值", "Default network values")],
            ["install", T("安裝碟指令，預設 --firstdisk=local", "Install-disk options, default --firstdisk=local")],
            ["root_password_hash", T("SHA-512 雜湊，可留空改用環境變數", "SHA-512 hash; or leave empty and use an env var")],
            ["enable_ssh ...", T("firstboot 各項設定的開關", "Switches for each first-boot setting")]]
    table(sl, 7.6, 1.9, 5.1, rows, [2.25, 2.85], row_h=0.55, size=11, head_fill=SKY)
    box(sl, 7.6, 5.95, 5.1, 0.55, [T("root 密碼雜湊：python build_ks_iso.py --hash-password", "Hash a root password: python build_ks_iso.py --hash-password")],
        fill=TINT, size=11, radius=0.05)


def s_verify(prs):
    sl = content(prs, T("裝完逐台驗證 VCF 前置條件", "Verify the VCF prerequisites on every host"),
                 T("verify_hosts.py：有任何 FAIL 就回傳 exit code 1", "verify_hosts.py: exit code 1 if anything FAILs"), GREEN)
    rows = [[T("檢查", "Check"), T("通過條件", "Pass when")],
            ["dns-fwd", T("FQDN 解析到 hosts.csv 的 IP", "FQDN resolves to the IP in hosts.csv")],
            ["dns-rev", T("IP 反解回 FQDN", "IP resolves back to the FQDN")],
            ["cert", T("憑證 CN / SAN 含 FQDN", "Certificate CN / SAN contains the FQDN")],
            ["name", T("主機名稱 = FQDN", "Host name = FQDN")],
            ["build", T("ESXi build = 指定的 BOM build", "ESXi build = the expected BOM build")],
            ["ntp", T("NTP 伺服器已設定且服務在跑", "NTP servers set and the service running")],
            ["time", T("與執行機器時間差 ≤ 5 秒", "Clock within 5 s of this machine")],
            ["ssh", T("SSH 已啟用", "SSH enabled")],
            ["vlan", T("管理網路與 VM Network VLAN 正確", "Management and VM Network VLANs correct")]]
    table(sl, 0.65, 1.55, 6.9, rows, [1.4, 5.5], row_h=0.49, size=12, head_fill=GREEN)
    out = ["esx01.example.com (192.0.2.11)",
           "  FAIL dns-fwd  no record",
           "  FAIL dns-rev  no PTR",
           "  PASS cert     esx01.example.com",
           "  PASS name     esx01.example.com",
           "  PASS build    9.1.1 build 25714478",
           "  PASS ntp      192.0.2.123 running=True",
           "  WARN time     -167.7s vs this machine",
           "  PASS ssh      running=True policy=on",
           "  PASS vlan     mgmt=0 vmnet=0 want=0"]
    text(sl, 7.95, 1.5, 4.75, 0.35, [T("Lab 實測輸出（主機名已改成範例值）", "Lab output (names replaced with examples)")],
         size=12, bold=True, color=GREEN)
    box(sl, 7.95, 1.9, 4.75, 3.15, [(o, {"font": "Consolas", "size": 10,
                                         "color": CRIMSON if "FAIL" in o else (ORANGE if "WARN" in o else NAVY)}) for o in out],
        fill=LIGHT, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP, margin=0.15, radius=0.05, space_after=1)
    text(sl, 7.95, 5.15, 4.75, 1.4, [
        T("lab 刻意沒建 DNS 紀錄，所以 dns 兩項 FAIL；time 的 WARN 是 lab 跳板機自己的時鐘快了",
          "DNS records were deliberately not created in the lab; the time WARN was the lab jump host's own clock"),
        T("DNS 與時間是用執行機器比對：請在使用客戶 DNS、時間已同步的跳板機執行",
          "DNS and time are checked from the machine running it: use a jump host on the customer DNS with synced time")],
        size=11, bullet=GREEN, space_after=6)


def s_lab(prs):
    sl = content(prs, T("Lab 實測：一台約 3 分鐘裝好", "Lab result: about 3 minutes per host"),
                 T("nested ESXi 9.1.1（build 25714478），UEFI 開機", "Nested ESXi 9.1.1 (build 25714478), UEFI boot"), GREEN)
    stats = [(T("約 3 分鐘", "~3 min"), T("開機到 firstboot 完成", "boot to first boot done"), GREEN),
             (T("停止", "Stopped"), T("清單外主機不安裝、不動磁碟", "unlisted host: no install, disks untouched"), GREEN),
             (T("3 分 53 秒", "3 m 53 s"), T("管理網路帶 VLAN tag（trunk）", "management VLAN tagged (trunk)"), GREEN),
             (T("3 分 35 秒", "3 m 35 s"), T("改用 UEFI HTTP Boot 也可行", "UEFI HTTP Boot works as well"), GREEN)]
    for i, (big, d, c) in enumerate(stats):
        x = 0.65 + i * 3.06
        box(sl, x, 1.6, 2.85, 1.75, fill=LIGHT, radius=0.06)
        box(sl, x, 1.6, 2.85, 0.08, fill=c, shape=MSO_SHAPE.RECTANGLE)
        text(sl, x + 0.15, 1.85, 2.55, 0.65, [big], size=26, bold=True, color=c, align=PP_ALIGN.CENTER)
        text(sl, x + 0.15, 2.6, 2.55, 0.65, [d], size=12, align=PP_ALIGN.CENTER)
    box(sl, 0.65, 3.65, 5.9, 0.5, [T("ESXi 9.1 安裝環境的發現", "What we learned about the ESXi 9.1 installer")],
        fill=TEAL, color=WHITE, bold=True, size=13, radius=0.05)
    text(sl, 0.75, 4.3, 5.75, 2.3, [
        T("沒有 tr 指令，字串處理改用 awk", "No tr command; use awk for string handling"),
        T("不認得的 kickstart 指令只會警告，然後改用 DHCP 繼續裝", "Unknown kickstart commands only warn; install continues on DHCP"),
        T("缺 install 指令才會停止安裝", "Only a missing install command stops the install"),
        T("/var/log 是 ramdisk，紀錄另存到 /scratch/log", "/var/log is a ramdisk; keep logs in /scratch/log")],
        size=12, bullet=TEAL, space_after=8)
    box(sl, 6.8, 3.65, 5.9, 0.5, [T("尚未驗證，上線時要確認", "Not yet verified; confirm at go-live")],
        fill=ORANGE, color=WHITE, bold=True, size=13, radius=0.05)
    text(sl, 6.9, 4.3, 5.75, 2.3, [
        T("Lenovo 實機與實機 XCC（xcc_redfish.py 只對模擬的 Redfish 測過，XCC 用 HTTP 掛 ISO 也還沒試）",
          "Lenovo hardware and a real XCC (Redfish tested against a simulator; XCC mounting over HTTP not yet tried)"),
        T("Lenovo custom ISO（lab 用的是另一家 OEM 的 9.1.1 ISO）", "Lenovo custom ISO (the lab used another OEM's 9.1.1 ISO)"),
        T("BIOS（legacy）開機", "BIOS (legacy) boot"),
        T("實體網卡在韌體階段帶 VLAN tag", "VLAN tagging at the physical NIC firmware stage")],
        size=12, bullet=ORANGE, space_after=8)


def s_checklist(prs):
    sl = content(prs, T("上線前確認清單", "Go-live checklist"),
                 T("先試裝一台，再整批執行", "Pilot one host, then run the batch"), GREEN)
    cols = [(T("跟客戶確認", "Confirm with the customer"), TEAL, [
        T("XCC 授權：XCC 要 Enterprise、XCC2 要 Platinum、XCC3 要 Premier",
          "XCC licence: Enterprise on XCC, Platinum on XCC2, Premier on XCC3"),
        T("開機順序：本機碟排在光碟前面，避免裝完又從 ISO 開機重裝",
          "Boot order: local disk ahead of the CD, so a finished host does not boot the ISO again"),
        T("開機碟：M.2 先做 RAID1，install 指定 M.2，避免清到 vSAN 資料碟",
          "Boot disk: M.2 in RAID1, point install at it so vSAN data disks are not wiped"),
        T("ISO：Lenovo custom image，build 對上 VCF 9.1.x BOM", "ISO: Lenovo custom image whose build matches the VCF 9.1.x BOM"),
        T("管理網路是 access 還是 trunk（VLAN ID）", "Management network: access port or trunk (VLAN ID)"),
        T("跳板機連得到所有 XCC；XCC 連得到 web server（防火牆放行 BMC 網段）",
          "Jump host reaches every XCC; every XCC reaches the web server (firewall open from the BMC network)")]),
        (T("上線當天", "On the day"), GREEN, [
        T("DNS 正反解、NTP 先建好", "Forward / reverse DNS and NTP in place"),
        T("試裝一台：curl 確認回 206，再看掛載、光碟開機、序號、安裝碟，裝完從本機碟開機",
          "Pilot one host: curl shows 206, then mount, CD boot, serial read, install disk, boot from disk afterwards"),
        T("整批執行：先看 dry run，裝好的主機都列在 skipped，再加 --execute",
          "Run the batch: in the dry run every installed host shows as skipped, then --execute"),
        T("跑 verify_hosts.py，全部 PASS 再接 VCF", "Run verify_hosts.py; go to VCF only when all PASS"),
        T("ISO 與 KS.CFG 內含密碼雜湊和 IP 規劃，裝完從 web server 移除",
          "The ISO and KS.CFG hold the password hash and IP plan; remove them from the web server afterwards")])]
    for ci, (head, c, items) in enumerate(cols):
        x = 0.65 + ci * 6.15
        box(sl, x, 1.55, 5.9, 0.55, [head], fill=c, color=WHITE, bold=True, size=14, radius=0.05)
        for i, it in enumerate(items):
            y = 2.3 + i * 0.74
            box(sl, x, y, 5.9, 0.66, fill=LIGHT, radius=0.05)
            box(sl, x + 0.18, y + 0.19, 0.28, 0.28, fill=WHITE, line=c, line_w=1.5, shape=MSO_SHAPE.RECTANGLE)
            text(sl, x + 0.62, y + 0.03, 5.15, 0.6, [it], size=12, anchor=MSO_ANCHOR.MIDDLE)


def drop_template_residue(prs, title):
    """Remove what the base deck leaves behind: the cover's talk track, its authors and its slide titles."""
    for sl in prs.slides:
        if sl.has_notes_slide:
            sl.notes_slide.notes_text_frame.text = ""
    cp = prs.core_properties
    cp.title, cp.author, cp.last_modified_by, cp.keywords, cp.revision = title, "", "", "", 1
    cp.created = cp.modified = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    for part in prs.part.package.iter_parts():
        if str(part.partname) == "/docProps/app.xml":
            part._blob = re.sub(rb"(?s)<(HeadingPairs|TitlesOfParts)>.*?</\1>", b"", part.blob)
        elif str(part.partname) == "/ppt/commentAuthors.xml":
            part._blob = re.sub(rb"(?s)<p:cmAuthor .*?(?:/>(?=<p:cmAuthor|</p:cmAuthorLst)|</p:cmAuthor>)", b"", part.blob)


def build(lang):
    global LANG
    LANG = lang
    prs = Presentation(BASE)
    ids = prs.slides._sldIdLst
    for sid in list(ids)[1:]:                 # keep only the template cover
        prs.part.drop_rel(sid.rId)
        ids.remove(sid)
    s_cover(prs)
    s_overview(prs)
    section(prs, "Section Header – Plum", T("挑戰與做法", "Challenge and Approach"),
            T("為什麼要用一顆共用 ISO", "Why one shared ISO"))
    s_challenge(prs)
    s_compare(prs)
    s_approach(prs)
    section(prs, "Section Header – Aqua", T("運作方式與執行", "How It Works"),
            T(["序號比對、firstboot、XCC 與 web server", "以及執行步驟"],
              ["Serial matching, first boot, XCC, web server", "and the run book"]))
    s_match(prs)
    s_firstboot(prs)
    s_xcc(prs)
    s_webserver(prs)
    s_flow(prs)
    s_commands(prs)
    s_inputs(prs)
    section(prs, "Section Header – Leaf", T("驗證與上線", "Verify and Go Live"),
            T("怎麼確認裝對了、上線前要準備什麼", "How to check the result and what to prepare"))
    s_verify(prs)
    s_lab(prs)
    s_checklist(prs)
    prs.slides.add_slide(layout(prs, "Thank You / Closing - Plum"))
    drop_template_residue(prs, T("ESXi 9.1 大量安裝", "ESXi 9.1 bulk installation"))
    out = os.path.join(HERE, "ESXi-Bulk-Install-XCC_%s.pptx" % lang)
    prs.save(out)
    print(out, len(prs.slides), "slides")


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    for lg in (["zh", "en"] if which == "all" else [which]):
        build(lg)
