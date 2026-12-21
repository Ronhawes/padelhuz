"""Padel clubs in Kenya, shown on the dashboard.

Compiled Dec 2026 from padelrevive.com/padel-in-kenya, courtpro.com and
do-padel.com. Court counts are left as None where no source gave one.
"""
from urllib.parse import quote_plus

# (name, city, area, courts, website)
_CLUBS = [
    # Nairobi
    ("Padel Kenya Gigiri", "Nairobi", "Gigiri Drive, off UN Crescent", 4, "https://padeltenniskenya.com/"),
    ("Padel Kenya Westlands", "Nairobi", "Westlands", None, None),
    ("Ace Padel Kenya", "Nairobi", "Mtama Lane, Parklands", 3, "https://www.acepadel.ke"),
    ("Air Padel – 9 Park Square", "Nairobi", "Ridgeways Springs Road", 4, "https://playtomic.com/clubs/air-padel-9-park-square"),
    ("Alloy Padel", "Nairobi", "Sarit, Karuna Road", 2, "https://playtomic.com/clubs/alloy-padel"),
    ("Arena Padel", "Nairobi", None, None, None),
    ("254 Racquet Club", "Nairobi", "Loresho Ridge", 2, "https://www.254racquetclub.com/"),
    ("B-Fit Arena", "Nairobi", "Academy Road, Karen", 3, "https://bfit.ke"),
    ("Destination Padel", "Nairobi", "Runda", 3, "https://playtomic.com/clubs/destination-padel"),
    ("Dojo Wellness Club", "Nairobi", "Ngong Road", 2, "https://www.dojokenya.com/"),
    ("Duma Padel Court", "Nairobi", "Ole Sereni Hotel", None, None),
    ("High Performance Tennis & Padel", "Nairobi", None, None, None),
    ("Kraftory Padel", "Nairobi", "Redhill Road", 3, "https://playtomic.com/clubs/kraftory-biergarten-padel"),
    ("Networks Padel Village", "Nairobi", "Village Market, Limuru Road", 6, "https://playtomic.com/clubs/networks-padel-village"),
    ("Padel 254", "Nairobi", "Goan Gymkhana, Ngara Road", 4, "https://playtomic.com/clubs/padel254"),
    ("Padel Mania", "Nairobi", "General Mathenge", 2, "https://playtomic.com/clubs/padel-mania"),
    ("Padel Next Door", "Nairobi", None, None, None),
    ("Padel Plus Sports", "Nairobi", "Bogani Road, Karen", 3, "https://www.padelplussports.com"),
    ("PLAYON Padel Jafferys", "Nairobi", "Jaffery Sports Club, Lavington", 2, "https://www.playonpadel.co.ke/"),
    ("Pro Padel Nairobi", "Nairobi", "Forest Road", 3, "https://playtomic.com/clubs/pro-padel-nairobi"),
    ("Pulse Padel Gigiri", "Nairobi", "Gigiri Lane", 2, "https://playtomic.com/clubs/pulse-padel-gigiri"),
    ("Rackets & Rascals", "Nairobi", "New Muthaiga Mall", 3, "https://playtomic.com/clubs/rackets-and-rascals"),
    ("Rackets & Rounds", "Nairobi", "4 Greenway, Westlands", 2, "https://playtomic.com/clubs/rackets-rounds"),
    ("Ridgeway Padel Club", "Nairobi", "Ridgeways", None, None),
    ("SD Padel Gigiri Courtyard", "Nairobi", "Gigiri", None, None),
    ("The Padel Point", "Nairobi", "Ngong Race Course", 4, "https://www.thepadelpointkenya.com/"),
    ("W Exclusive Wellness & Fitness", "Nairobi", None, None, "https://wgym.co.ke/"),
    ("Zen Padel Kenya", "Nairobi", "Lower Kabete Road", 2, "https://padel.zengarden.co.ke/"),
    # Mombasa
    ("Bellpoint Arena", "Mombasa", None, None, "https://bellpointarena.com/"),
    ("Jimmy's Padel", "Mombasa", "Kongoni Road", None, None),
    ("Mvita Padel", "Mombasa", "Kaunda Avenue", None, "https://www.mvitapadel.com/"),
    ("PLAYON Padel Creekside Nyali", "Mombasa", "Tudor Creek, off Nyali Bridge", None, "https://playonpadel.co.ke/"),
    ("PLAYON Padel Academy & Club", "Mombasa", "Mombasa City Mall, Malindi Road", None, "https://www.playonpadel.co.ke/"),
    ("Rooftop Padel", "Mombasa", "Greenwood Drive, Nyali", 2, "https://rooftoppadel.co.ke/"),
    ("Serve & Turf Padel", "Mombasa", "Mwamba Drive", None, "https://serveandturf.co.ke/"),
    ("Smash Zone Padel", "Mombasa", "Chopit, Kizingo", None, "https://smashzone.ke/"),
    ("Tudor Padel", "Mombasa", "Tom Mboya Road", None, "https://tudorpadel.com/"),
    # Coast and up-country
    ("Fomo Padel Kilifi", "Kilifi", None, None, None),
    ("Padel Force Kilifi", "Kilifi", None, None, None),
    ("Vineria Watamu Padel House", "Watamu", None, None, None),
    ("Nakuru Tennis & Padel Coaching", "Nakuru", None, None, None),
    ("Pavillion Sports Club", "Nakuru", None, None, None),
    ("Eldoret Club", "Eldoret", "Kapseret", None, "https://eldoretclub.co.ke/"),
    ("The Padel Point Nanyuki", "Nanyuki", None, None, None),
]


def _club(name, city, area, courts, website):
    return {"name": name, "city": city, "area": area, "courts": courts,
            "website": website,
            "map": "https://www.google.com/maps/search/?api=1&query="
                   + quote_plus(f"{name} {area or ''} {city} Kenya")}


CLUBS = [_club(*c) for c in _CLUBS]
# cities in the order they first appear above (Nairobi, Mombasa, then the rest)
CLUB_CITIES = list(dict.fromkeys(c["city"] for c in CLUBS))
