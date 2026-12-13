"""Opening things on the phone the person is talking from.

A web page on an iPhone cannot see inside other apps, but it can open them through
their links (`whatsapp://`, `tel:`), hand them something (`sms:...&body=`,
`comgooglemaps://?daddr=`), and run the person's own Shortcuts. The page does the
opening; this only decides the link.
"""

from __future__ import annotations

import re

#: Apps by the names people use, to the link that opens them on an iPhone.
#: shortcut: well-known apps only; anything else needs a link or a Shortcut, add more when asked for.
APPS: dict[str, str] = {
    "google photos": "googlephotos://",
    "photos": "photos-redirect://",
    "whatsapp": "whatsapp://",
    "instagram": "instagram://",
    "youtube": "youtube://",
    "spotify": "spotify://",
    "gmail": "googlegmail://",
    "google maps": "comgooglemaps://",
    "maps": "maps://",
    "messages": "sms:",
    "phone": "tel:",
    "mail": "message://",
    "calendar": "calshow://",
    "notes": "mobilenotes://",
    "reminders": "x-apple-reminderkit://",
    "music": "music://",
    "apple music": "music://",
    "chrome": "googlechrome://",
    "google": "google://",
    "google drive": "googledrive://",
    "telegram": "tg://",
    "linkedin": "linkedin://",
    "x": "twitter://",
    "twitter": "twitter://",
    "facebook": "fb://",
    "snapchat": "snapchat://",
    "netflix": "nflx://",
    "uber": "uber://",
    "settings": "App-prefs:",
    "shortcuts": "shortcuts://",
    "app store": "itms-apps://",
    "files": "shareddocuments://",
    "facetime": "facetime://",
    "outlook": "ms-outlook://",
    "teams": "msteams://",
    "zoom": "zoomus://",
}

# What a page may hand to the phone: an app link or a web address, never script or a local file.
_SCHEME = re.compile(r"^(?P<scheme>[a-z][a-z0-9+.-]*):", re.I)
_REFUSED = {"javascript", "data", "file", "blob", "vbscript", "about"}


def phone_link(target: str) -> tuple[str, str] | None:
    """(name to say, link to open) for `target`, or None when there is no way to know it."""
    wanted = target.strip()
    if m := _SCHEME.match(wanted):
        if m["scheme"].lower() in _REFUSED:
            return None
        return wanted, wanted
    name = re.sub(r"\s+", " ", wanted.lower().removesuffix(" app")).strip(" .!?")
    name = re.sub(r"^the ", "", name)
    if name in APPS:
        return target.strip(), APPS[name]
    if re.fullmatch(r"[\w-]+(\.[\w-]+)+(/\S*)?", name):  # a website: "gmail.com"
        return target.strip(), f"https://{name}"
    return None
