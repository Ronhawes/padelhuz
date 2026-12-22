"""Padel clubs in Kenya, shown on the dashboard.

Compiled Dec 2026 from padelrevive.com/padel-in-kenya, courtpro.com,
do-padel.com and KPF's club finder (kenyapadelfederation.com/find-clubs),
which is the source for the KPF-affiliated flag, phones and bookings of
affiliated clubs. Fields are left empty where no source gave them.
"""
from urllib.parse import quote_plus

PLAYTOMIC = "https://playtomic.com/clubs/"


def club(name, city, area=None, courts=None, website=None, book=None,
         phone=None, kpf=False):
    """book: the club's Playtomic slug, e.g. "padel254"."""
    return {"name": name, "city": city, "area": area, "courts": courts,
            "website": website, "book": PLAYTOMIC + book if book else None,
            "phone": phone, "tel": "".join(ch for ch in phone if ch in "+0123456789") if phone else None,
            "kpf": kpf,
            "map": "https://www.google.com/maps/search/?api=1&query="
                   + quote_plus(f"{name} {area or ''} {city} Kenya")}


CLUBS = [
    # Nairobi
    club("Padel Kenya Gigiri", "Nairobi", "Gigiri Social Club, Gigiri Drive", 4,
         "https://gigirisocialclub.com/", "padel-kenya-gigiri", "+254 798 400 900", kpf=True),
    club("Padel Kenya Westlands", "Nairobi", "2 Peponi Road, Westlands", None,
         None, "padel-kenya-westlands", "+254 798 400 900", kpf=True),
    club("Ace Padel Kenya", "Nairobi", "Aga Khan Sports Centre, Mtama Lane, Parklands", 3,
         "https://www.acepadel.ke", "ace-padel-kenya", "0796 517 090", kpf=True),
    club("Air Padel – 9 Park Square", "Nairobi", "Ridgeways Springs Road", 4,
         book="air-padel-9-park-square"),
    club("Alloy Padel", "Nairobi", "Sarit, Karuna Road", 2, book="alloy-padel"),
    club("Arena Padel", "Nairobi"),
    club("254 Racquet Club", "Nairobi", "Loresho Ridge", 2,
         "https://www.254racquetclub.com/", "254-racquet-club", "+254 719 254 254", kpf=True),
    club("B-Fit Arena", "Nairobi", "Academy Road, Karen", 3,
         "https://bfit.ke", "b-fit-arena", "+254 748 233 348", kpf=True),
    club("Destination Padel", "Nairobi", "Runda", 3, book="destination-padel"),
    club("Dojo Wellness Club", "Nairobi", "Ngong Road", 2,
         "https://www.dojokenya.com/", "dojo-wellness-club"),
    club("Duma Padel Court", "Nairobi", "Ole Sereni Hotel"),
    club("High Performance Tennis & Padel", "Nairobi"),
    club("Kraftory Padel", "Nairobi", "Redhill Road", 3,
         None, "kraftory-biergarten-padel", "0113 555 777", kpf=True),
    club("Networks Padel Village", "Nairobi", "Gigiri, off Limuru Road", 6,
         None, "networks-padel-village", "+254 117 917 777", kpf=True),
    club("Padel 254", "Nairobi", "Goan Gymkhana, Ngara Road", 4,
         None, "padel254", "+254 741 254 000", kpf=True),
    club("Padel Mania", "Nairobi", "General Mathenge", 2, book="padel-mania"),
    club("Padel Next Door", "Nairobi"),
    club("Padel Plus Sports", "Nairobi", "Bogani Road, Karen", 3,
         "https://www.padelplussports.com", "padel-plus-sports"),
    club("PLAYON Padel Jafferys", "Nairobi", "Jaffery Sports Club, Lavington", 2,
         "https://www.playonpadel.co.ke/", "playon-padel-kenya-jafferys-nairobi"),
    club("PLAYON Padel Rhapta", "Nairobi", "Rhapta Road, Westlands", 3,
         "https://www.playonpadel.co.ke/", "playon-padel-kenya-rhapta-rd-westlands",
         "+254 706 668 702", kpf=True),
    club("Pro Padel Nairobi", "Nairobi", "Forest Road", 3,
         None, "pro-padel-nairobi", "+254 700 777 077", kpf=True),
    club("Pulse Padel Gigiri", "Nairobi", "Gigiri Lane", 2, book="pulse-padel-gigiri"),
    club("Rackets & Rascals", "Nairobi", "New Muthaiga Mall", 3, book="rackets-and-rascals"),
    club("Rackets & Rounds", "Nairobi", "4 Greenway, Westlands", 2, book="rackets-rounds"),
    club("Ridgeway Padel Club", "Nairobi", "Ridgeways"),
    club("SD Padel Gigiri Courtyard", "Nairobi", "Gigiri"),
    club("The Padel Point Race Course", "Nairobi", "Ngong Race Course, Ngong Road", 4,
         "https://www.thepadelpointkenya.com/", "the-padel-point-nairobi",
         "+254 712 351 237", kpf=True),
    club("The Padel Point Westlands", "Nairobi", "Westlands", None,
         "https://www.thepadelpointkenya.com/", "the-padel-point-westlands",
         "+254 712 351 237", kpf=True),
    club("W Exclusive Wellness & Fitness", "Nairobi", website="https://wgym.co.ke/"),
    club("Zen Padel Kenya", "Nairobi", "Lower Kabete Road", 2,
         "https://padel.zengarden.co.ke/", "zen-padel-kenya"),
    # Mombasa
    club("Bellpoint Arena", "Mombasa", website="https://bellpointarena.com/"),
    club("Jimmy's Padel", "Mombasa", "Kongoni Road"),
    club("Mvita Padel", "Mombasa", "Kaunda Avenue", website="https://www.mvitapadel.com/"),
    club("PLAYON Padel Creekside Nyali", "Mombasa", "Tudor Creek, off Nyali Bridge",
         website="https://playonpadel.co.ke/", book="playon-padel-kenya-creekside-nyali"),
    club("PLAYON Padel Academy & Club", "Mombasa", "Mombasa City Mall, Malindi Road",
         website="https://www.playonpadel.co.ke/"),
    club("Rooftop Padel", "Mombasa", "Greenwood Drive, Nyali", 2,
         "https://rooftoppadel.co.ke/"),
    club("Serve & Turf Padel", "Mombasa", "Mwamba Drive", website="https://serveandturf.co.ke/"),
    club("Smash Zone Padel", "Mombasa", "Chopit, Kizingo", website="https://smashzone.ke/"),
    club("Tudor Padel", "Mombasa", "Tom Mboya Road", website="https://tudorpadel.com/"),
    # Coast and up-country
    club("Fomo Padel Kilifi", "Kilifi"),
    club("Padel Force Kilifi", "Kilifi"),
    club("Vineria Watamu Padel House", "Watamu"),
    club("Nakuru Tennis & Padel Coaching", "Nakuru"),
    club("Pavillion Sports Club", "Nakuru"),
    club("Eldoret Club", "Eldoret", "Kapseret", website="https://eldoretclub.co.ke/"),
    club("The Padel Point Nanyuki", "Nanyuki", "Cottage Hospital Road", None,
         "https://www.thepadelpointkenya.com/", "the-padel-point-nanyuki",
         "+254 712 351 237", kpf=True),
]

# cities in the order they first appear above (Nairobi, Mombasa, then the rest)
CLUB_CITIES = list(dict.fromkeys(c["city"] for c in CLUBS))
