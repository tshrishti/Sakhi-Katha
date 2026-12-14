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

    rich_orders = [
        ("Cotton Shirt", "cotton_shirt", 60, 320, "in_production", real_buyer.id),
        ("Cotton Tablecloth", "tablecloth", 40, 420, "settled", fake_buyer.id),
        ("Zip Utility Pouch", "pouch", 75, 125, "closed", real_buyer.id),
        ("Printed Saree", "saree", 25, 650, "ready_for_delivery", fake_buyer.id),
        ("Kitchen Apron", "apron", 100, 195, "blocked", real_buyer.id),
        ("Canvas Tote Bag", "tote_bag", 150, 220, "closed", fake_buyer.id),
    ]
    now = time.time()
    existing_markers = {
        str(o.data.get("demo_seed"))
        for o in s.scalars(select(db.Order).where(db.Order.group_id == g.id)).all()
    }
    for index, (product, product_key, qty, price, status, buyer_id) in enumerate(rich_orders):
        marker = f"rich-demo-{product_key}-{buyer_id}"
        if marker in existing_markers:
            continue
        due = now - (index + 1) * 86400 if status in ("closed",) else now + (index + 2) * 86400
        rich_assignments = [
            {"member": member.id, "name": member.name, "stage": "cutting", "units": qty,
             "rate": 12 if product_key == "cotton_shirt" else 8,
             "expected_pay": qty * (12 if product_key == "cotton_shirt" else 8)},
            {"member": kavita.id, "name": kavita.name, "stage": "stitching", "units": qty,
             "rate": 45 if product_key == "cotton_shirt" else 18,
             "expected_pay": qty * (45 if product_key == "cotton_shirt" else 18)},
            {"member": pooja.id, "name": pooja.name, "stage": "packing", "units": qty,
             "rate": 6,
             "expected_pay": qty * 6},
        ]
        delivery = {"shipments": [], "delivered": qty if status == "closed" else 0, "blocked": None}
        if status == "closed":
            delivery["shipments"] = [{"i": 0, "qty": qty, "courier": "Demo Courier",
                                      "tracking": f"DEMO{1000 + index}", "received": qty,
                                      "signoff": {"ts": due, "by": buyer_id}, "ts": due - 86400}]
        if status == "blocked":
            delivery["blocked"] = {"reason": "Colour was not available from the local supplier", "prev": "in_production"}
        order = db.Order(
            group_id=g.id, buyer_id=buyer_id, status=status,
            created=now - (8 + index) * 86400,
            data={
                "demo_seed": marker,
                "order": {"product": product, "product_key": product_key, "qty": qty,
                          "offered_price": price, "deadline_days": 7,
                          "colour": ("Blue", "Green", "Maroon", "Yellow", "Red", "Natural")[index],
                          "specifications": f"Demo {product} order for complete dashboard coverage"},
                "unclear": [], "declined": [], "disputes": [],
                "quote": price - 5, "due_at": due,
                "plan": {"assignments": rich_assignments, "feasible": True, "issues": []},
                "progress": {
                    f"{member.id}:cutting": qty if status in ("settled", "ready_for_delivery", "closed") else qty * 3 // 4,
                    f"{kavita.id}:stitching": qty if status in ("settled", "ready_for_delivery", "closed") else qty // 2,
                    f"{pooja.id}:packing": qty if status in ("settled", "ready_for_delivery", "closed") else qty // 3,
                },
                "approvals": {"leader": True, "members": [member.id, kavita.id, pooja.id]},
                "delivery": delivery,
                "checklist": [{"id": "finish", "label": "Clean finishing"},
                              {"id": "colour", "label": "Match requested colour"}],
            },
        )
        s.add(order); s.flush()
        s.add(db.QualitySpec(order_id=order.id,
                             checklist=order.data["checklist"], tolerance_pct=5,
                             approved_by_leader=True, version=1))
        s.add(db.BuyerPayment(order_id=order.id, status="paid" if status == "closed" else "advance",
                              amount=price * qty * (1 if status == "closed" else 0.25),
                              paid_at=now - index * 86400,
                              note="Demo milestone payment", actor_id=buyer_id))
        existing_markers.add(marker)

    s.flush()
    for order in s.scalars(select(db.Order).where(db.Order.group_id == g.id)).all():
        if not order.data.get("demo_seed"):
            continue
        if order.status == "closed":
            existing = s.scalars(select(db.BuyerRating).where(db.BuyerRating.order_id == order.id)).first()
            if not existing:
                s.add(db.BuyerRating(order_id=order.id, buyer_id=order.buyer_id,
                                     group_id=g.id, stars=5 if order.id % 2 else 4,
                                     comment="Excellent finishing and timely communication.",
                                     created=now))

    leader = s.scalars(select(db.User).where(
        db.User.group_id == g.id, db.User.role == "leader", db.User.active == True
    )).first()
    if leader:
        for message, recipient in (
            ("Please keep a 10-piece sample ready for the next quality review.", member),
            ("Kavita, update your stitching progress before evening.", kavita),
            ("Packing materials arrive tomorrow. Keep the dispatch area clear.", pooja),
        ):
            exists = s.scalars(select(db.Notice).where(db.Notice.group_id == g.id,
                                                       db.Notice.message == message)).first()
            if not exists:
                s.add(db.Notice(group_id=g.id, user_id=recipient.id, sender_id=leader.id,
                                message=message, created=now))

        leave = s.scalars(select(db.LeaveRequest).where(db.LeaveRequest.group_id == g.id,
                                                        db.LeaveRequest.user_id == member.id)).first()
        if not leave:
            s.add(db.LeaveRequest(group_id=g.id, user_id=member.id,
                                  days=[time.strftime("%Y-%m-%d", time.localtime(now + 86400)),
                                        time.strftime("%Y-%m-%d", time.localtime(now + 2 * 86400))],
                                  reason="Family event",
                                  status="pending", created=now, updated=now))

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
            "delivery": {"shipments": [], "delivered": 0, "blocked": None,
                         "qc": {"counted": 80, "owed": 80, "match": True,
                                "note": "Demo ready-for-dispatch quantity check",
                                "by": None, "ts": now}},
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
        officer = s.scalars(select(db.User).where(db.User.role == "officer", db.User.active == True)).first()
        if not officer:
            s.add(db.User(phone="+919000000009", name="Mission Officer", role="officer",
                          consent_at=time.time(), lang="en"))
        s.flush()
        _ensure_demo_data(s, g)
        join_code = os.getenv("GROUP_JOIN_CODE", "").strip()
        if join_code and not s.scalars(select(db.GroupInvite).where(db.GroupInvite.code == join_code)).first():
            s.add(db.GroupInvite(code=join_code, group_id=g.id, active=True))
        s.commit()
