"""First-run setup. Creates the SHG group and the programme owner from environment variables.
When DEMO_DATA=1, it also adds clearly fictional demo accounts and orders for dashboard demonstrations."""
import os
import time
import db
from sqlalchemy import select

def owner_phone():
    from auth import norm
    p = os.getenv("OWNER_PHONE", "").strip()
    return norm(p) if p else None

def _ensure_demo_data(s, g):
    if os.getenv("DEMO_DATA", "0") != "1":
        return

    catalogue = [
        ("cloth_bag", "Handmade Cloth Bag", "Reusable cotton bag, handmade by the group.", "bag", 78, "/assets/cloth-bag.svg"),
        ("kurta", "Cotton Kurta", "Comfortable printed cotton kurta in custom colours.", "piece", 245, "/assets/cotton-kurta.svg"),
        ("cushion_cover", "Embroidered Cushion Cover", "Hand-finished cushion cover for homes and gifting.", "piece", 180, "/assets/cushion-cover.svg"),
        ("tote_bag", "Canvas Tote Bag", "Strong everyday tote with reinforced handles.", "piece", 220, "/assets/tote-bag.jpg"),
        ("cotton_shirt", "Cotton Shirt", "Comfortable everyday shirt available in group-selected colours.", "piece", 320, "/assets/cotton-shirt.jpg"),
        ("pillow_cover", "Printed Pillow Cover", "Soft decorative pillow cover for home and gifting.", "piece", 150, "/assets/pillow-cover.jpg"),
        ("apron", "Kitchen Apron", "Reusable cotton apron for kitchens, cafes and workshops.", "piece", 195, "/assets/apron.jpg"),
        ("pouch", "Zip Utility Pouch", "Compact handmade pouch for accessories and everyday use.", "piece", 125, "/assets/pouch.jpg"),
        ("tablecloth", "Cotton Tablecloth", "Table cloth with a clean handmade finish.", "piece", 420, "/assets/tablecloth.jpg"),
        ("saree", "Printed Saree", "Light printed saree available in selected colours and patterns.", "piece", 650, "/assets/saree.jpg"),
    ]
    for key, name, description, unit, price, image_url in catalogue:
        item = s.scalars(select(db.CatalogueItem).where(db.CatalogueItem.key == key)).first()
        if not item:
            s.add(db.CatalogueItem(key=key, name=name, description=description, unit=unit,
                                   price=price, image_url=image_url, active=True))

    buyers = [
        ("+917827815488", "Sanjana", "hi"),
        ("+919876500101", "Meera Boutique", "en"),
        ("+919876500102", "Aaradhya Store", "hing"),
    ]
    members = [
        ("+918810627776", "Shrishti", ["cutting", "finishing"], 40),
        ("+919876500201", "Kavita Devi", ["stitching"], 30),
        ("+919876500202", "Anjali Kumari", ["stitching", "finishing"], 35),
        ("+919876500203", "Pooja Singh", ["packing"], 50),
        ("+919876500204", "Neha Verma", ["cutting"], 45),
    ]

    for phone, name, lang in buyers:
        u = s.scalars(select(db.User).where(db.User.phone == phone)).first()
        if not u:
            s.add(db.User(phone=phone, name=name, role="buyer", consent_at=time.time(), lang=lang))
        elif u.role == "buyer":
            u.name, u.active, u.lang = name, True, lang

    for phone, name, skills, capacity in members:
        u = s.scalars(select(db.User).where(db.User.phone == phone)).first()
        if not u:
            s.add(db.User(phone=phone, name=name, role="seller", group_id=g.id,
                          skills=skills, capacity=capacity, consent_at=time.time(), lang="hi"))
        else:
            u.name, u.role, u.group_id, u.skills, u.capacity, u.active = name, "seller", g.id, skills, capacity, True

    s.flush()

    real_buyer = s.scalars(select(db.User).where(db.User.phone == "+917827815488")).first()
    fake_buyer = s.scalars(select(db.User).where(db.User.phone == "+919876500101")).first()
    member = s.scalars(select(db.User).where(db.User.phone == "+918810627776")).first()
    kavita = s.scalars(select(db.User).where(db.User.phone == "+919876500201")).first()
    pooja = s.scalars(select(db.User).where(db.User.phone == "+919876500203")).first()
    if not real_buyer or not fake_buyer or not member or not kavita or not pooja:
        s.commit()
        return

    has_demo_orders = any(
        o.data.get("demo_seed") is True
        for o in s.scalars(select(db.Order).where(db.Order.group_id == g.id)).all()
    )
    if has_demo_orders:
        s.commit()
        return

    now = time.time()
    submitted = db.Order(
        group_id=g.id, buyer_id=real_buyer.id, status="submitted", created=now - 7200,
        data={
            "demo_seed": True,
            "order": {"product": "Cloth bag", "product_key": "cloth_bag", "qty": 120,
                      "offered_price": 78, "deadline_days": 7, "colour": "Blue",
                      "specifications": "Drawstring bag, cotton fabric"},
            "unclear": [], "declined": [], "disputes": [],
            "checklist": [{"id": "colour", "label": "Blue cotton fabric"}],
        },
    )
    s.add(submitted); s.flush()

    assignments = [
        {"member": member.id, "name": member.name, "stage": "cutting", "units": 200},
        {"member": kavita.id, "name": kavita.name, "stage": "stitching", "units": 200},
        {"member": pooja.id, "name": pooja.name, "stage": "packing", "units": 200},
    ]
    in_production = db.Order(
        group_id=g.id, buyer_id=real_buyer.id, status="in_production", created=now - 3 * 86400,
        data={
            "demo_seed": True,
            "order": {"product": "Cotton kurta", "product_key": "kurta", "qty": 200,
                      "offered_price": 245, "deadline_days": 5, "colour": "Maroon",
                      "specifications": "Printed cotton kurtas with finishing"},
            "unclear": [], "declined": [], "disputes": [],
            "quote": 232,
            "due_at": now + 2 * 86400,
            "started_at": now - 86400,
            "plan": {"assignments": assignments},
            "progress": {
                f"{member.id}:cutting": 180,
                f"{kavita.id}:stitching": 145,
                f"{pooja.id}:packing": 130,
            },
            "approvals": {"leader": True, "members": [member.id, kavita.id, pooja.id]},
            "checklist": [{"id": "colour", "label": "Maroon fabric"}, {"id": "finish", "label": "Neat stitching"}],
        },
    )
    s.add(in_production); s.flush()

    ready = db.Order(
        group_id=g.id, buyer_id=fake_buyer.id, status="ready_for_delivery", created=now - 8 * 86400,
        data={
            "demo_seed": True,
            "order": {"product": "Cloth bag", "product_key": "cloth_bag", "qty": 80,
                      "offered_price": 65, "deadline_days": 4, "colour": "Green",
                      "specifications": "Reusable grocery bags"},
            "unclear": [], "declined": [], "disputes": [],
            "quote": 62, "due_at": now + 86400,
            "delivery": {"shipments": [], "blocked": None},
        },
    )
    s.add(ready); s.flush()

    ledger = db.DBLedger()
    ledger.append("order.submitted", {"qty": 120, "product": "Cloth bag"}, f"buyer:{real_buyer.id}", submitted.id, s=s)
    leader = s.scalars(select(db.User).where(
        db.User.group_id == g.id, db.User.role == "leader", db.User.active == True
    )).first()
    ledger.append("order.started", {"qty": 200, "product": "Cotton kurta"},
                  f"leader:{leader.id}" if leader else "system:demo", in_production.id, s=s)
    ledger.append("order.ready_for_delivery", {"qty": 80, "product": "Cloth bag"}, f"buyer:{fake_buyer.id}", ready.id, s=s)
    s.commit()

def ensure():
    db.Base.metadata.create_all(db.engine); db.ensure_columns()
    with db.S() as s:
        g = s.scalars(select(db.Group)).first()
        if not g:
            g = db.Group(name=os.getenv("GROUP_NAME", "My SHG"), village=os.getenv("GROUP_VILLAGE", ""), block=os.getenv("GROUP_BLOCK", ""), district=os.getenv("GROUP_DISTRICT", ""))
            s.add(g); s.flush()
        phone = owner_phone()
        if phone and not s.scalars(select(db.User).where(db.User.phone == phone)).first():
            role = os.getenv("OWNER_ROLE", "leader")
            if role not in ("leader", "buyer", "seller", "officer"): role = "leader"
            s.add(db.User(phone=phone, name=os.getenv("OWNER_NAME", "Owner"), role=role, group_id=g.id if role in ("leader", "seller") else None,
                          skills=["cutting", "stitching", "finishing", "packing"] if role == "seller" else [], capacity=30 if role == "seller" else 0, lang=os.getenv("OWNER_LANG", "en")))
        leader_phone = "+919315138344"
        if not s.scalars(select(db.User).where(db.User.phone == leader_phone)).first():
            s.add(db.User(phone=leader_phone, name=os.getenv("OWNER_NAME", "Priyancy"), role="leader",
                          group_id=g.id, consent_at=time.time(), lang="en"))
        s.flush()
        _ensure_demo_data(s, g)
        join_code = os.getenv("GROUP_JOIN_CODE", "").strip()
        if join_code and not s.scalars(select(db.GroupInvite).where(db.GroupInvite.code == join_code)).first():
            s.add(db.GroupInvite(code=join_code, group_id=g.id, active=True))
        s.commit()
