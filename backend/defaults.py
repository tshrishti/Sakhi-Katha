"""Product templates (recipes). Each template is the DEFAULT rate card for a product; a group's own approved, versioned
rate card (db.RateCard, see ratecards.py) overrides it. Adding a product type = adding one entry here."""
import re

TEMPLATES = {
    "cloth_bag": {
        "label": "Cloth bag", "unit": "bag", "words": ["bag", "bags", "jhola", "thaila", "thaile", "thailay", "tote", "ಚೀಲ", "ಚೀಲಗಳು", "ಬ್ಯಾಗ್"],
        "stages": [{"name": "cutting", "rate": 5, "workers": 1}, {"name": "stitching", "rate": 16, "workers": 2},
                   {"name": "finishing", "rate": 8, "workers": 2}, {"name": "packing", "rate": 4, "workers": 1}],
        "cost": {"material": 38, "minutes": 40, "hourly": 50, "overhead_pct": 8, "margin_pct": 10},
    },
    "kurta": {
        "label": "Cotton kurta", "unit": "kurta", "words": ["kurta", "kurtas", "kurti", "kurtis", "shirt", "shirts"],
        "stages": [{"name": "cutting", "rate": 12, "workers": 1}, {"name": "stitching", "rate": 45, "workers": 2},
                   {"name": "finishing", "rate": 15, "workers": 2}, {"name": "packing", "rate": 6, "workers": 1}],
        "cost": {"material": 140, "minutes": 110, "hourly": 50, "overhead_pct": 8, "margin_pct": 12},
    },
    "cushion_cover": {
        "label": "Embroidered cushion cover", "unit": "piece", "words": ["cushion", "cushions", "pillow", "cover", "covers"],
        "stages": [{"name": "cutting", "rate": 6, "workers": 1}, {"name": "embroidery", "rate": 18, "workers": 2},
                   {"name": "finishing", "rate": 5, "workers": 1}, {"name": "packing", "rate": 3, "workers": 1}],
        "cost": {"material": 95, "minutes": 70, "hourly": 50, "overhead_pct": 8, "margin_pct": 10},
    },
    "tote_bag": {
        "label": "Canvas tote bag", "unit": "piece", "words": ["tote", "canvas", "bag"],
        "stages": [{"name":"cutting","rate":7,"workers":1},{"name":"stitching","rate":20,"workers":2},{"name":"finishing","rate":8,"workers":1},{"name":"packing","rate":4,"workers":1}],
        "cost": {"material": 55, "minutes": 50, "hourly":50, "overhead_pct":8, "margin_pct":10},
    },
    "cotton_shirt": {
        "label":"Cotton shirt","unit":"piece","words":["shirt","shirts","cotton shirt"],
        "stages":[{"name":"cutting","rate":14,"workers":1},{"name":"stitching","rate":48,"workers":2},{"name":"finishing","rate":16,"workers":1},{"name":"packing","rate":6,"workers":1}],
        "cost":{"material":160,"minutes":100,"hourly":50,"overhead_pct":8,"margin_pct":12},
    },
    "pillow_cover": {
        "label":"Printed pillow cover","unit":"piece","words":["pillow","pillow cover","cushion cover"],
        "stages":[{"name":"cutting","rate":5,"workers":1},{"name":"printing","rate":12,"workers":1},{"name":"finishing","rate":6,"workers":1},{"name":"packing","rate":3,"workers":1}],
        "cost":{"material":70,"minutes":45,"hourly":50,"overhead_pct":8,"margin_pct":10},
    },
    "apron": {
        "label":"Kitchen apron","unit":"piece","words":["apron","kitchen apron"],
        "stages":[{"name":"cutting","rate":7,"workers":1},{"name":"stitching","rate":18,"workers":2},{"name":"finishing","rate":5,"workers":1},{"name":"packing","rate":3,"workers":1}],
        "cost":{"material":85,"minutes":55,"hourly":50,"overhead_pct":8,"margin_pct":10},
    },
    "pouch": {
        "label":"Zip utility pouch","unit":"piece","words":["pouch","zip pouch","utility pouch"],
        "stages":[{"name":"cutting","rate":5,"workers":1},{"name":"stitching","rate":14,"workers":2},{"name":"finishing","rate":4,"workers":1},{"name":"packing","rate":2,"workers":1}],
        "cost":{"material":45,"minutes":40,"hourly":50,"overhead_pct":8,"margin_pct":10},
    },
    "tablecloth": {
        "label":"Cotton tablecloth","unit":"piece","words":["tablecloth","table cloth","table cover"],
        "stages":[{"name":"cutting","rate":10,"workers":1},{"name":"finishing","rate":12,"workers":2},{"name":"pressing","rate":5,"workers":1},{"name":"packing","rate":3,"workers":1}],
        "cost":{"material":210,"minutes":65,"hourly":50,"overhead_pct":8,"margin_pct":10},
    },
    "saree": {
        "label":"Printed saree","unit":"piece","words":["saree","sari","printed saree"],
        "stages":[{"name":"checking","rate":8,"workers":1},{"name":"finishing","rate":15,"workers":2},{"name":"folding","rate":4,"workers":1},{"name":"packing","rate":3,"workers":1}],
        "cost":{"material":390,"minutes":50,"hourly":50,"overhead_pct":8,"margin_pct":12},
    },
}
DEFAULT_PRODUCT = "cloth_bag"
STAGES, COST = TEMPLATES[DEFAULT_PRODUCT]["stages"], TEMPLATES[DEFAULT_PRODUCT]["cost"]   # kept for old imports
UNIT_WORDS = sorted({w for t in TEMPLATES.values() for w in t["words"]} | {"piece", "pieces", "pcs", "pc"}, key=len, reverse=True)

def detect(text):
    """Map free text ('cloth bags', 'kurti', 'Product: kurta') to a template key, or None if it matches nothing."""
    t = (text or "").lower()
    for key, tpl in TEMPLATES.items():
        if key.replace("_", " ") in t or any(re.search(rf"\b{re.escape(w)}\b", t) for w in tpl["words"]): return key
    return None
