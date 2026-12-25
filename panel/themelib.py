"""Settings > Theme Settings: the look of the whole system (panel, sign-in page, customer portal) from a few settings.

Every value is checked here (a hex colour or a key from a fixed list), so what css() returns is safe to put in a page.
The five ready colours are the hand-made blocks in app.css (<html data-color="...">); any other colour is worked out
here: text and links are darkened (or lightened in dark mode) as far as needed to stay readable."""
import colorsys
import re

READY = {"violet": "#6D28D9", "blue": "#1D4ED8", "teal": "#0F766E", "orange": "#C2410C", "crimson": "#BE123C"}
FONTS = {"plex": ("IBM Plex Sans", '"IBM Plex Sans"'), "inter": ("Inter", '"Inter"'),
         "jakarta": ("Plus Jakarta Sans", '"Plus Jakarta Sans"'), "system": ("Device font (Segoe UI, Roboto...)", "system-ui")}
SIDES = {"light": "White", "dark": "Dark", "accent": "Main colour", "custom": "Own colour"}
BACKS = {"tint": "Light shade of the main colour", "plain": "Plain grey"}
CORNERS = {"square": ("Square", (2, 3, 4)), "normal": ("Normal", (6, 8, 12)), "round": ("Round", (10, 14, 20))}
MODES = {"device": "Same as the device", "light": "Light", "dark": "Dark"}
SIZES = {"small": ("Small", (10, 12, 13, 15, 18, 25)), "medium": ("Medium", (11, 13, 14, 16, 20, 28)),
         "large": ("Large", (12, 14, 15, 17, 22, 30))}
DENSITIES = {"comfortable": "Comfortable", "compact": "Compact"}
SIDEBARS = {"expanded": "Expanded", "collapsed": "Collapsed (icons only)"}
DEFAULTS = {"theme_accent": READY["violet"], "theme_side": "light", "theme_side_hex": "#1E1B4B", "theme_back": "tint",
            "theme_font": "plex", "theme_corners": "normal", "theme_mode": "device",
            "theme_font_size": "medium", "theme_density": "comfortable", "theme_sidebar": "expanded"}
LISTS = {"theme_side": SIDES, "theme_back": BACKS, "theme_font": FONTS, "theme_corners": CORNERS, "theme_mode": MODES,
         "theme_font_size": SIZES, "theme_density": DENSITIES, "theme_sidebar": SIDEBARS}


def hex_of(value):
    """'#1a2b3c', '1a2b3c' or '#abc' as '#1A2B3C'; None when it is not a colour."""
    v = str(value or "").strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{3}", v):
        v = "".join(c * 2 for c in v)
    return "#" + v.upper() if re.fullmatch(r"[0-9a-fA-F]{6}", v) else None


def clean(values):
    """(settings, wrong keys): every theme setting, with the default in place of anything missing or not allowed."""
    out, wrong = {}, []
    for k, default in DEFAULTS.items():
        v = values.get(k)
        good = v if (k in LISTS and v in LISTS[k]) else hex_of(v) if k not in LISTS else None
        if good is None and v not in (None, ""):
            wrong.append(k)
        out[k] = good or default
    return out, wrong


def _rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def _lum(h):
    c = [v / 255 for v in _rgb(h)]
    r, g, b = (v / 12.92 if v <= .03928 else ((v + .055) / 1.055) ** 2.4 for v in c)
    return .2126 * r + .7152 * g + .0722 * b


def contrast(a, b):
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + .05) / (lo + .05)


def _hls(h):
    return colorsys.rgb_to_hls(*(v / 255 for v in _rgb(h)))


def _hex(hue, light, sat):
    return "#%02X%02X%02X" % tuple(round(v * 255) for v in colorsys.hls_to_rgb(hue, min(max(light, 0), 1), min(max(sat, 0), 1)))


def readable(h, against, need, step):
    """The colour itself when it reads well on `against`, else darker (step < 0) or lighter until it does."""
    hue, light, sat = _hls(h)
    while contrast(h, against) < need and light != (1 if step > 0 else 0):
        light = min(max(light + step, 0), 1)
        h = _hex(hue, light, sat)
    return h


def ink_on(h):
    return "#FFFFFF" if contrast(h, "#FFFFFF") >= contrast(h, "#111111") else "#111111"


def _alpha(h, a):
    return "rgb(%d %d %d / %s)" % (_rgb(h) + (a,))


def _vars(d):
    return " ".join("--%s: %s;" % kv for kv in d.items())


def _colour(h):
    """(light, dark) variables for a colour that has no ready block in app.css."""
    hue, _l, sat = _hls(h)
    s = min(sat, .75)
    a = readable(h, "#FFFFFF", 5, -.01)
    ah, al, asat = _hls(a)
    deep, soft, text = _hex(ah, al * .78, asat), _hex(hue, .945, s), _hex(hue, .09, s * .7)
    light = {"accent": a, "accent-hover": deep, "accent-soft": soft, "accent-ring": _alpha(a, ".35"), "info-text": deep, "on-accent": "#FFFFFF",
             "bg": _hex(hue, .977, s * .8), "border": _hex(hue, .905, s * .6), "border-strong": _hex(hue, .85, s * .55), "text": text, "surface-2": soft,
             "side-bg": "#FFFFFF", "side-ink": _hex(hue, .23, s * .4), "side-ink-strong": text, "side-line": _hex(hue, .85, s * .55),
             "side-hover": soft, "side-active": _hex(hue, .915, s), "side-icon-on": deep, "side-on-ink": deep}
    d = readable(h, _hex(hue, .11, s * .45), 7, .01)
    dh, dl, ds = _hls(d)
    tint = _alpha(d, ".18")
    dark = {"accent": d, "accent-hover": _hex(dh, dl + (1 - dl) * .35, ds), "accent-soft": tint, "accent-ring": _alpha(d, ".45"), "info-text": d,
            "on-accent": "#111111", "bg": _hex(hue, .06, s * .5), "surface": _hex(hue, .11, s * .45), "surface-2": _hex(hue, .155, s * .42),
            "border": _hex(hue, .225, s * .4), "border-strong": _hex(hue, .33, s * .36), "text": "#F3F4F8",
            "side-bg": _hex(hue, .08, s * .5), "side-ink": "#C9CEDC", "side-ink-strong": "#FFFFFF", "side-line": _hex(hue, .225, s * .4),
            "side-hover": tint, "side-active": tint, "side-icon-on": "#FFFFFF", "side-on-ink": "#FFFFFF"}
    return light, dark


def _side(bg):
    ink = ink_on(bg)
    return {"side-bg": bg, "side-ink": _alpha(ink, ".86"), "side-ink-strong": ink, "side-line": _alpha(ink, ".22"), "side-hover": _alpha(ink, ".12"),
            "side-active": _alpha(ink, ".2"), "side-icon-on": ink, "side-on-ink": ink}


def css(t):
    """The <style> that goes after app.css. Only what differs from app.css is written."""
    out, root, day, night = [], ":root:root", ':root:root:not([data-theme="dark"])', ':root:root[data-theme="dark"]'
    accent = t["theme_accent"]
    if name(t) == "custom":
        light, dark = _colour(accent)
        out += ["%s { %s }" % (day, _vars(light)), "%s { %s }" % (night, _vars(dark))]
        # the main buttons wear exactly the chosen colour, with black or white text, whichever reads better
        out.append("%s .btn.primary:not(.green):not(.red):not(:hover) { background: %s; border-color: %s; color: %s; }"
                   % (day, accent, light["accent"], ink_on(accent)))
        # those of the dashboard's quick row other than the first are plain on purpose
        out.append("%s .dash-v .quick .btn.primary:not(.green):not(.red):not(:hover):not(:first-child) { background: var(--surface); border-color: var(--border); color: var(--text); }" % day)
    if t["theme_back"] == "plain":
        out.append("%s { --bg: #F5F6F8; --surface-2: #F1F5F9; --border: #E2E8F0; --border-strong: #CBD5E1; --text: #0F172A; }" % day)
        out.append("%s { --bg: #0B0E14; --surface: #14181F; --surface-2: #1D222B; --border: #2A303B; --border-strong: #3E4653; }" % night)
    if t["theme_side"] != "light":
        bg = {"dark": "#111827", "custom": t["theme_side_hex"]}.get(t["theme_side"]) or readable(accent, "#FFFFFF", 5, -.01)
        out.append("%s { %s }" % (day, _vars(_side(bg))))
        out.append("%s .side .nav .nav-sub { background: var(--side-bg); }" % day)
        out.append("%s .side .nav .nav-sub a { color: var(--side-ink); }" % day)
        out.append("%s .side .nav .nav-sub a:hover { background: var(--side-hover); color: var(--side-ink-strong); }" % day)
        out.append("%s .side .nav .nav-sub a.on { background: var(--side-active); color: var(--side-ink-strong); }" % day)
        out.append("%s .side .brand-mark circle.ring-outer, %s .side .brand-mark circle.ring-inner { stroke: var(--side-ink-strong); }" % (day, day))
        out.append("%s .side .brand-mark circle.ring-dot { fill: var(--side-ink-strong); }" % day)
    if t["theme_font"] != "plex":
        out.append("%s { --font-name: %s; }" % (root, FONTS[t["theme_font"]][1]))
    if t["theme_corners"] != "normal":
        sm, md, lg = CORNERS[t["theme_corners"]][1]
        out.append("%s { --r-sm: %dpx; --r-md: %dpx; --r-lg: %dpx; }" % (root, sm, md, lg))
        out.append(".side .nav-link, .side .nav-group > summary, .side .nav-logout button, .side .nav-sub a, .dash-v .panel, .dash-v .kcard, .dash-v .stat { border-radius: var(--r-md); }")
    if t["theme_font_size"] != "medium":
        xs, sm, base, lg, xl, xxl = SIZES[t["theme_font_size"]][1]
        out.append("%s { --text-xs: %dpx; --text-sm: %dpx; --text-base: %dpx; --text-lg: %dpx; --text-xl: %dpx; --text-2xl: %dpx; }"
                   % (root, xs, sm, base, lg, xl, xxl))
        # the sizes app.css writes in px (menu, buttons, profile...) follow by the same step
        out.append("%s { --fs-d: %dpx; }" % (root, base - SIZES["medium"][1][2]))
    if t["theme_density"] == "compact":
        # not on phones, where a row is a card; the selectors are as strong as those of app.css they replace
        out.append("@media (min-width: 768px) { .tbl td, .tbl.subs:not(.compact) td, .avp-pk .tbl td, .usr-tbl .tbl td { padding-top: 6px; padding-bottom: 6px; }"
                   " .tbl th { padding-top: 7px; padding-bottom: 7px; } }")
    return "\n".join(out)


def name(t):
    """The data-color of <html>: a ready colour's name, else "custom"."""
    return next((n for n, h in READY.items() if h == t["theme_accent"]), "custom")


def view(settings):
    """What the page heads need."""
    t, _wrong = clean(settings)
    return {"name": name(t), "css": css(t), "mode": t["theme_mode"], "font": FONTS[t["theme_font"]][1],
            "sidebar": t["theme_sidebar"]}
