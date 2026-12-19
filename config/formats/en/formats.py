"""How a date is written when a template does not say.

Django's English is American: "Dec. 17, 2026, 2:24 p.m.". Everywhere the templates do
say, they write "17 Dec 2026, 14:24", so this makes the rest agree.
"""

DATE_FORMAT = "j M Y"
DATETIME_FORMAT = "j M Y, H:i"
SHORT_DATE_FORMAT = "j M Y"
SHORT_DATETIME_FORMAT = "j M Y, H:i"
TIME_FORMAT = "H:i"
