"""业务服务层：所有写操作与权限校验都在服务端完成，数据库约束作为最后一道防线。"""
import random
import string
from datetime import datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import text

import search
from models import Product

# 角色与权限矩阵：服务端统一裁决，前端隐藏按钮只是体验优化
ROLE_LABELS = {"admin": "系统管理员", "operator": "仓库操作员", "viewer": "普通查询用户"}
ROLE_PERMISSIONS = {
    "admin": {"product.manage", "supplier.manage", "stock.operate", "order.view",
              "stats.view", "user.manage", "search.use"},
    "operator": {"stock.operate", "order.view", "stats.view", "search.use"},
    "viewer": {"search.use"},
}
ORDER_TYPE_LABELS = {"in": "采购入库", "out": "销售出库", "return": "退货入库"}
ORDER_NO_PREFIX = {"in": "IN", "out": "OUT", "return": "RTN"}


class BusinessError(Exception):
    """可直接展示给用户的业务异常。"""


def has_perm(role: str, perm: str) -> bool:
    return perm in ROLE_PERMISSIONS.get(role, set())


def parse_positive_int(raw, field: str) -> int:
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        raise BusinessError(f"{field}必须是整数")
    if value <= 0:
        raise BusinessError(f"{field}必须大于 0")
    return value


def parse_non_negative_int(raw, field: str, default: int | None = None) -> int:
    text_val = "" if raw is None else str(raw).strip()
    if not text_val and default is not None:
        return default
    try:
        value = int(text_val)
    except ValueError:
        raise BusinessError(f"{field}必须是整数")
    if value < 0:
        raise BusinessError(f"{field}不能为负数")
    return value


def parse_amount(raw, field: str, allow_zero: bool = True) -> Decimal:
    try:
        value = Decimal(str(raw).strip())
    except (InvalidOperation, TypeError, ValueError):
        raise BusinessError(f"{field}必须是数字")
    if value < 0 or (value == 0 and not allow_zero):
        raise BusinessError(f"{field}必须{'大于' if not allow_zero else '不小于'} 0")
    if value > Decimal("99999999.99"):
        raise BusinessError(f"{field}超出允许范围")
    return value.quantize(Decimal("0.01"))


def clean_text(raw, field: str, max_len: int, required: bool = False) -> str:
    value = (raw or "").strip()
    if required and not value:
        raise BusinessError(f"{field}不能为空")
    if len(value) > max_len:
        raise BusinessError(f"{field}长度不能超过 {max_len} 个字符")
    return value


# ----------------------------------------------------------------------
# 商品
# ----------------------------------------------------------------------
def create_product(session, form: dict) -> Product:
    name = clean_text(form.get("name"), "商品名称", 100, required=True)
    category_id = parse_positive_int(form.get("category_id"), "商品类别")
    supplier_id_raw = (form.get("supplier_id") or "").strip()
    supplier_id = parse_positive_int(supplier_id_raw, "供应商") if supplier_id_raw else None
    price = parse_amount(form.get("price"), "售价")
    cost = parse_amount(form.get("cost") or "0", "成本价")
    warn_stock = parse_non_negative_int(form.get("warn_stock"), "预警库存", default=10)
    stock = parse_non_negative_int(form.get("stock"), "初始库存", default=0)
    description = clean_text(form.get("description"), "商品描述", 500)
    status = form.get("status") or "on_sale"
    if status not in ("on_sale", "off_sale"):
        raise BusinessError("商品状态不合法")

    _assert_category_exists(session, category_id)
    if supplier_id:
        _assert_supplier_exists(session, supplier_id)

    product = Product(
        name=name,
        category_id=category_id,
        supplier_id=supplier_id,
        price=price,
        cost=cost,
        stock=stock,
        warn_stock=warn_stock,
        description=description,
        status=status,
        image_url=clean_text(form.get("image_url"), "图片地址", 255) or None,
    )
    session.add(product)
    session.flush()
    search.upsert_product(
        product,
        _category_name(session, category_id),
        _supplier_name(session, supplier_id),
    )
    return product


def update_product(session, product_id: int, form: dict) -> Product:
    product = session.get(Product, product_id)
    if product is None:
        raise BusinessError("商品不存在或已被删除")

    name = clean_text(form.get("name"), "商品名称", 100, required=True)
    category_id = parse_positive_int(form.get("category_id"), "商品类别")
    supplier_id_raw = (form.get("supplier_id") or "").strip()
    supplier_id = parse_positive_int(supplier_id_raw, "供应商") if supplier_id_raw else None
    _assert_category_exists(session, category_id)
    if supplier_id:
        _assert_supplier_exists(session, supplier_id)

    product.name = name
    product.category_id = category_id
    product.supplier_id = supplier_id
    product.price = parse_amount(form.get("price"), "售价")
    product.cost = parse_amount(form.get("cost") or "0", "成本价")
    product.warn_stock = parse_non_negative_int(form.get("warn_stock"), "预警库存", default=10)
    product.description = clean_text(form.get("description"), "商品描述", 500)
    status = form.get("status") or "on_sale"
    if status not in ("on_sale", "off_sale"):
        raise BusinessError("商品状态不合法")
    product.status = status
    product.image_url = clean_text(form.get("image_url"), "图片地址", 255) or None
    session.flush()
    # 业务数据变更后立即同步检索索引，避免搜到过期信息
    search.upsert_product(
        product,
        _category_name(session, category_id),
        _supplier_name(session, supplier_id),
    )
    return product


def delete_product(session, product_id: int) -> None:
    product = session.get(Product, product_id)
    if product is None:
        raise BusinessError("商品不存在或已被删除")
    used = session.execute(
        text("SELECT COUNT(*) FROM stock_order_item WHERE product_id = :pid"), {"pid": product_id}
    ).scalar_one()
    if used:
        raise BusinessError("该商品已有出入库记录，不能删除，请改为下架")
    session.delete(product)
    session.flush()
    search.delete_product(product_id)


def _assert_category_exists(session, category_id: int) -> None:
    if session.execute(
        text("SELECT 1 FROM category WHERE id = :id"), {"id": category_id}
    ).first() is None:
        raise BusinessError("商品类别不存在")


def _assert_supplier_exists(session, supplier_id: int) -> None:
    if session.execute(
        text("SELECT 1 FROM supplier WHERE id = :id"), {"id": supplier_id}
    ).first() is None:
        raise BusinessError("供应商不存在")


def _category_name(session, category_id: int) -> str:
    row = session.execute(
        text("SELECT name FROM category WHERE id = :id"), {"id": category_id}
    ).first()
    return row[0] if row else ""


def _supplier_name(session, supplier_id: int | None) -> str:
    if not supplier_id:
        return ""
    row = session.execute(
        text("SELECT name FROM supplier WHERE id = :id"), {"id": supplier_id}
    ).first()
    return row[0] if row else ""


# ----------------------------------------------------------------------
# 出入库（核心事务）
# ----------------------------------------------------------------------
def _new_order_no(order_type: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    tail = "".join(random.choices(string.ascii_uppercase + string.digits, k=4))
    return f"{ORDER_NO_PREFIX[order_type]}{stamp}{tail}"


def create_stock_order(session, operator_id: int, order_type: str, items: list[dict],
                       remark: str = "") -> int:
    """一张单据一个事务：写单据 -> 写明细 -> 改库存，任一步失败整体回滚。

    items 形如 [{'product_id': 1, 'quantity': '5', 'unit_price': '19.9'}, ...]
    """
    if order_type not in ORDER_TYPE_LABELS:
        raise BusinessError("单据类型不合法")
    remark = clean_text(remark, "备注", 200)
    if not items:
        raise BusinessError("请至少添加一条出入库明细")

    parsed, seen = [], set()
    for item in items:
        pid = parse_positive_int(item.get("product_id"), "商品")
        if pid in seen:
            raise BusinessError("同一张单据中商品不能重复，请合并数量")
        seen.add(pid)
        parsed.append(
            {
                "product_id": pid,
                "quantity": parse_positive_int(item.get("quantity"), "数量"),
                "unit_price": parse_amount(item.get("unit_price"), "单价"),
            }
        )

    # 按主键升序统一加锁，避免并发场景下交叉等待导致死锁
    ids = sorted(p["product_id"] for p in parsed)
    placeholders = ", ".join(f":p{i}" for i in range(len(ids)))
    rows = session.execute(
        text(
            f"SELECT id, name, stock, status FROM product "
            f"WHERE id IN ({placeholders}) ORDER BY id FOR UPDATE"
        ),
        {f"p{i}": pid for i, pid in enumerate(ids)},
    ).mappings().all()
    stock_map = {r["id"]: r for r in rows}

    total = Decimal("0.00")
    for p in parsed:
        row = stock_map.get(p["product_id"])
        if row is None:
            raise BusinessError(f"商品 ID {p['product_id']} 不存在或已被删除")
        if order_type == "out":
            if row["status"] != "on_sale":
                raise BusinessError(f"商品《{row['name']}》已下架，不能出库")
            if row["stock"] < p["quantity"]:
                raise BusinessError(
                    f"库存不足：《{row['name']}》当前库存 {row['stock']}，本次出库 {p['quantity']}"
                )
        total += p["unit_price"] * p["quantity"]

    order_no = _new_order_no(order_type)
    session.execute(
        text(
            "INSERT INTO stock_order (order_no, order_type, operator_id, remark, total_amount) "
            "VALUES (:no, :type, :uid, :remark, :amount)"
        ),
        {
            "no": order_no,
            "type": order_type,
            "uid": operator_id,
            "remark": remark or None,
            "amount": total,
        },
    )
    order_id = session.execute(text("SELECT LAST_INSERT_ID()")).scalar_one()
    for p in parsed:
        session.execute(
            text(
                "INSERT INTO stock_order_item (order_id, product_id, quantity, unit_price) "
                "VALUES (:oid, :pid, :qty, :price)"
            ),
            {"oid": order_id, "pid": p["product_id"], "qty": p["quantity"],
             "price": p["unit_price"]},
        )
        delta = -p["quantity"] if order_type == "out" else p["quantity"]
        session.execute(
            text("UPDATE product SET stock = stock + :delta WHERE id = :pid"),
            {"delta": delta, "pid": p["product_id"]},
        )
    return order_id


# ----------------------------------------------------------------------
# 查询与统计（自行编写的多表 JOIN / 聚合 SQL）
# ----------------------------------------------------------------------
def list_products(session, role: str, keyword="", category_id="", price_min="", price_max="",
                  status="", low_stock=False) -> list[dict]:
    sql = [
        "SELECT p.id, p.name, p.price, p.stock, p.warn_stock, p.status, p.description,"
        "       c.name AS category_name, s.name AS supplier_name",
        "FROM product p",
        "JOIN category c ON c.id = p.category_id",
        "LEFT JOIN supplier s ON s.id = p.supplier_id",
        "WHERE 1 = 1",
    ]
    params = {}
    # 普通查询用户只能看到在售商品：权限过滤写在 SQL 里，而不是页面里
    if role == "viewer":
        sql.append("AND p.status = 'on_sale'")
    if keyword:
        sql.append("AND (p.name LIKE :kw OR p.description LIKE :kw)")
        params["kw"] = f"%{keyword}%"
    if category_id:
        sql.append("AND p.category_id = :cid")
        params["cid"] = category_id
    if price_min:
        sql.append("AND p.price >= :pmin")
        params["pmin"] = parse_amount(price_min, "最低价格")
    if price_max:
        sql.append("AND p.price <= :pmax")
        params["pmax"] = parse_amount(price_max, "最高价格")
    if status in ("on_sale", "off_sale"):
        sql.append("AND p.status = :st")
        params["st"] = status
    if low_stock:
        sql.append("AND p.stock <= p.warn_stock")
    sql.append("ORDER BY p.updated_at DESC, p.id DESC")
    return [dict(r) for r in session.execute(text(" ".join(sql)), params).mappings().all()]


def category_summary(session, role: str | None = None) -> list[dict]:
    """按类别聚合：商品数、库存件数、库存金额。普通用户仅统计在售商品。"""
    on_sale = " AND p.status = 'on_sale'" if role == "viewer" else ""
    sql = text(
        f"""
        SELECT c.id,
               c.name AS category_name,
               COUNT(p.id) AS product_count,
               COALESCE(SUM(p.stock), 0) AS stock_qty,
               COALESCE(SUM(p.price * p.stock), 0) AS stock_amount,
               COALESCE(AVG(p.price), 0) AS avg_price
        FROM category c
        LEFT JOIN product p ON p.category_id = c.id{on_sale}
        GROUP BY c.id, c.name
        ORDER BY stock_amount DESC, c.id
        """
    )
    return [dict(r) for r in session.execute(sql).mappings().all()]


def supplier_summary(session, role: str | None = None) -> list[dict]:
    """供应商供货统计：JOIN 供应商与商品。普通用户仅统计在售商品。"""
    on_sale = " AND p.status = 'on_sale'" if role == "viewer" else ""
    sql = text(
        f"""
        SELECT s.id,
               s.name AS supplier_name,
               COUNT(p.id) AS product_count,
               COALESCE(SUM(p.stock), 0) AS stock_qty
        FROM supplier s
        LEFT JOIN product p ON p.supplier_id = s.id{on_sale}
        GROUP BY s.id, s.name
        ORDER BY product_count DESC, s.id
        """
    )
    return [dict(r) for r in session.execute(sql).mappings().all()]


def order_type_summary(session) -> list[dict]:
    """按单据类型聚合：先按单据汇总明细件数，再关联单头，避免多明细单据金额重复累计。"""
    sql = text(
        """
        SELECT o.order_type,
               COUNT(*) AS order_count,
               COALESCE(SUM(i.qty), 0) AS item_qty,
               COALESCE(SUM(o.total_amount), 0) AS total_amount
        FROM stock_order o
        LEFT JOIN (
            SELECT order_id, SUM(quantity) AS qty
            FROM stock_order_item
            GROUP BY order_id
        ) i ON i.order_id = o.id
        GROUP BY o.order_type
        """
    )
    return [dict(r) for r in session.execute(sql).mappings().all()]


def low_stock_products(session, limit: int = 10, role: str | None = None) -> list[dict]:
    on_sale = " AND p.status = 'on_sale'" if role == "viewer" else ""
    sql = text(
        f"""
        SELECT p.id, p.name, p.stock, p.warn_stock, c.name AS category_name
        FROM product p
        JOIN category c ON c.id = p.category_id
        WHERE p.stock <= p.warn_stock{on_sale}
        ORDER BY (p.stock - p.warn_stock) ASC
        LIMIT :lim
        """
    )
    return [dict(r) for r in session.execute(sql, {"lim": limit}).mappings().all()]


def list_orders(session, order_type: str = "", limit: int = 50) -> list[dict]:
    sql = [
        "SELECT o.id, o.order_no, o.order_type, o.total_amount, o.created_at, o.remark,",
        "       u.username, u.real_name, COUNT(i.id) AS item_count",
        "FROM stock_order o",
        "JOIN app_user u ON u.id = o.operator_id",
        "LEFT JOIN stock_order_item i ON i.order_id = o.id",
    ]
    params = {"lim": limit}
    if order_type in ORDER_TYPE_LABELS:
        sql.append("WHERE o.order_type = :t")
        params["t"] = order_type
    sql.append("GROUP BY o.id, o.order_no, o.order_type, o.total_amount, o.created_at, "
               "o.remark, u.username, u.real_name")
    sql.append("ORDER BY o.id DESC LIMIT :lim")
    return [dict(r) for r in session.execute(text(" ".join(sql)), params).mappings().all()]


def get_order_detail(session, order_id: int) -> tuple[dict | None, list[dict]]:
    head = session.execute(
        text(
            """
            SELECT o.id, o.order_no, o.order_type, o.total_amount, o.created_at, o.remark,
                   u.username, u.real_name
            FROM stock_order o
            JOIN app_user u ON u.id = o.operator_id
            WHERE o.id = :oid
            """
        ),
        {"oid": order_id},
    ).mappings().first()
    if head is None:
        return None, []
    items = session.execute(
        text(
            """
            SELECT i.product_id, p.name AS product_name, c.name AS category_name,
                   i.quantity, i.unit_price, (i.quantity * i.unit_price) AS amount
            FROM stock_order_item i
            JOIN product p ON p.id = i.product_id
            JOIN category c ON c.id = p.category_id
            WHERE i.order_id = :oid
            ORDER BY i.id
            """
        ),
        {"oid": order_id},
    ).mappings().all()
    return dict(head), [dict(r) for r in items]
