"""智能商品与库存管理系统 —— Flask 应用入口。

分层：templates(展示) -> app.py(路由/权限) -> services.py(业务/事务) -> models.py / SQL
智能检索：search.py(SeekDB 向量检索) + MySQL 回表（价格、类别、库存、权限过滤）
"""
from decimal import Decimal

from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import text
from werkzeug.security import check_password_hash, generate_password_hash

import services
from config import Config
from db import engine, session_scope
from search import semantic_search
from services import (
    ORDER_TYPE_LABELS,
    ROLE_LABELS,
    BusinessError,
    has_perm,
)

app = Flask(__name__)
app.config["SECRET_KEY"] = Config.SECRET_KEY
app.config["JSON_AS_ASCII"] = False


# ----------------------------------------------------------------------
# 请求上下文与权限
# ----------------------------------------------------------------------
@app.before_request
def load_user():
    g.user = None
    user_id = session.get("user_id")
    if not user_id:
        return
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT id, username, role, real_name, is_active FROM app_user WHERE id = :id"),
            {"id": user_id},
        ).mappings().first()
    if row is None or not row["is_active"]:
        session.clear()
        return
    g.user = dict(row)


def login_required(view):
    def wrapper(*args, **kwargs):
        if not g.user:
            flash("请先登录", "warning")
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)

    wrapper.__name__ = view.__name__
    return wrapper


def perm_required(perm: str):
    def decorator(view):
        def wrapper(*args, **kwargs):
            if not g.user:
                flash("请先登录", "warning")
                return redirect(url_for("login", next=request.path))
            if not has_perm(g.user["role"], perm):
                abort(403)
            return view(*args, **kwargs)

        wrapper.__name__ = view.__name__
        return wrapper

    return decorator


@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", code=403,
                           message="当前角色无权执行该操作（已由服务端拦截）"), 403


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", code=404, message="页面或数据不存在"), 404


@app.context_processor
def inject_globals():
    return {
        "current_user": g.get("user"),
        "ROLE_LABELS": ROLE_LABELS,
        "ORDER_TYPE_LABELS": ORDER_TYPE_LABELS,
        "can": lambda p: bool(g.get("user")) and has_perm(g.user["role"], p),
    }


@app.template_filter("money")
def money(value):
    if value is None:
        return "0.00"
    return f"{Decimal(str(value)):,.2f}"


# ----------------------------------------------------------------------
# 登录 / 登出
# ----------------------------------------------------------------------
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT * FROM app_user WHERE username = :u"), {"u": username}
            ).mappings().first()
        if row is None or not check_password_hash(row["password_hash"], password):
            flash("用户名或密码错误", "error")
        elif not row["is_active"]:
            flash("账号已被停用，请联系管理员", "error")
        else:
            session.clear()
            session["user_id"] = row["id"]
            flash(f"欢迎回来，{row['real_name'] or row['username']}", "success")
            return redirect(request.args.get("next") or url_for("dashboard"))
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("已退出登录", "success")
    return redirect(url_for("login"))


# ----------------------------------------------------------------------
# 首页
# ----------------------------------------------------------------------
@app.route("/")
@login_required
def dashboard():
    role = g.user["role"]
    where_clause = " WHERE status = 'on_sale'" if role == "viewer" else ""
    with session_scope() as s:
        lows = services.low_stock_products(s, role=role)
        summary = services.category_summary(s, role=role)
        orders = services.list_orders(s, limit=5) if has_perm(role, "order.view") else []
        totals = s.execute(
            text(f"SELECT COUNT(*) AS pcs, COALESCE(SUM(stock), 0) AS qty, "
                 f"COALESCE(SUM(price * stock), 0) AS amount FROM product{where_clause}")
        ).mappings().first()
    return render_template("dashboard.html", lows=lows, summary=summary, orders=orders,
                           totals=totals)


# ----------------------------------------------------------------------
# 商品
# ----------------------------------------------------------------------
@app.route("/products")
@login_required
def products():
    filters = {
        "keyword": request.args.get("keyword", "").strip(),
        "category_id": request.args.get("category_id", "").strip(),
        "price_min": request.args.get("price_min", "").strip(),
        "price_max": request.args.get("price_max", "").strip(),
        "status": request.args.get("status", "").strip(),
        "low_stock": request.args.get("low_stock") == "1",
    }
    try:
        with session_scope() as s:
            rows = services.list_products(s, g.user["role"], **filters)
            categories = s.execute(text("SELECT id, name FROM category ORDER BY id")).mappings().all()
    except BusinessError as e:
        flash(str(e), "error")
        return redirect(url_for("products"))
    return render_template("products.html", rows=rows, categories=categories, filters=filters)


@app.route("/products/new", methods=["GET", "POST"])
@perm_required("product.manage")
def product_new():
    with session_scope() as s:
        categories = s.execute(text("SELECT id, name FROM category ORDER BY id")).mappings().all()
        suppliers = s.execute(text("SELECT id, name FROM supplier ORDER BY id")).mappings().all()
        if request.method == "POST":
            try:
                p = services.create_product(s, request.form)
                flash(f"商品《{p.name}》已创建，并同步写入 SeekDB 向量索引", "success")
                return redirect(url_for("products"))
            except BusinessError as e:
                flash(str(e), "error")
    return render_template("product_form.html", product=None, categories=categories,
                           suppliers=suppliers)


@app.route("/products/<int:pid>/edit", methods=["GET", "POST"])
@perm_required("product.manage")
def product_edit(pid):
    with session_scope() as s:
        categories = s.execute(text("SELECT id, name FROM category ORDER BY id")).mappings().all()
        suppliers = s.execute(text("SELECT id, name FROM supplier ORDER BY id")).mappings().all()
        product = s.execute(
            text("SELECT * FROM product WHERE id = :id"), {"id": pid}
        ).mappings().first()
        if product is None:
            abort(404)
        if request.method == "POST":
            try:
                services.update_product(s, pid, request.form)
                flash("商品已更新，检索索引已同步", "success")
                return redirect(url_for("products"))
            except BusinessError as e:
                flash(str(e), "error")
                product = {**dict(product), **request.form.to_dict()}
    return render_template("product_form.html", product=product, categories=categories,
                           suppliers=suppliers)


@app.route("/products/<int:pid>/delete", methods=["POST"])
@perm_required("product.manage")
def product_delete(pid):
    try:
        with session_scope() as s:
            services.delete_product(s, pid)
        flash("商品已删除，向量索引同步清除", "success")
    except BusinessError as e:
        flash(str(e), "error")
    return redirect(url_for("products"))


# ----------------------------------------------------------------------
# 供应商
# ----------------------------------------------------------------------
@app.route("/suppliers", methods=["GET", "POST"])
@login_required
def suppliers():
    if request.method == "POST":
        if not has_perm(g.user["role"], "supplier.manage"):
            abort(403)
        name = (request.form.get("name") or "").strip()
        try:
            if not name:
                raise BusinessError("供应商名称不能为空")
            with session_scope() as s:
                exists = s.execute(
                    text("SELECT 1 FROM supplier WHERE name = :n"), {"n": name}
                ).first()
                if exists:
                    raise BusinessError("供应商名称已存在")
                s.execute(
                    text("INSERT INTO supplier (name, contact, phone, address) "
                         "VALUES (:n, :c, :p, :a)"),
                    {
                        "n": name,
                        "c": (request.form.get("contact") or "").strip() or None,
                        "p": (request.form.get("phone") or "").strip() or None,
                        "a": (request.form.get("address") or "").strip() or None,
                    },
                )
            flash("供应商已添加", "success")
        except BusinessError as e:
            flash(str(e), "error")
        return redirect(url_for("suppliers"))

    with session_scope() as s:
        rows = services.supplier_summary(s, role=g.user["role"])
    return render_template("suppliers.html", rows=rows)


# ----------------------------------------------------------------------
# 出入库
# ----------------------------------------------------------------------
@app.route("/stock")
@perm_required("stock.operate")
def stock_page():
    order_type = request.args.get("type", "in")
    if order_type not in ORDER_TYPE_LABELS:
        order_type = "in"
    with session_scope() as s:
        items = [dict(r) for r in s.execute(
            text("""
                 SELECT p.id, p.name, p.price, p.stock, p.status, c.name AS category_name
                 FROM product p JOIN category c ON c.id = p.category_id
                 WHERE p.status = 'on_sale' ORDER BY p.name
                 """)
        ).mappings().all()]
    return render_template("stock.html", order_type=order_type, products=items)


@app.route("/stock/submit", methods=["POST"])
@perm_required("stock.operate")
def stock_submit():
    order_type = request.form.get("order_type", "in")
    items = []
    for pid, qty, price in zip(
        request.form.getlist("product_id"),
        request.form.getlist("quantity"),
        request.form.getlist("unit_price"),
    ):
        if pid.strip():
            items.append({"product_id": pid, "quantity": qty, "unit_price": price})
    try:
        with session_scope() as s:
            order_id = services.create_stock_order(
                s, g.user["id"], order_type, items, request.form.get("remark", "")
            )
        flash(f"{ORDER_TYPE_LABELS[order_type]}成功，单据号 #{order_id}，库存已更新", "success")
        return redirect(url_for("order_detail", order_id=order_id))
    except BusinessError as e:
        flash(f"操作失败：{e}（事务已回滚，库存未发生变化）", "error")
        return redirect(url_for("stock_page", type=order_type))


@app.route("/orders")
@perm_required("order.view")
def orders():
    order_type = request.args.get("type", "")
    with session_scope() as s:
        rows = services.list_orders(s, order_type)
    return render_template("orders.html", rows=rows, order_type=order_type)


@app.route("/orders/<int:order_id>")
@perm_required("order.view")
def order_detail(order_id):
    with session_scope() as s:
        head, items = services.get_order_detail(s, order_id)
    if head is None:
        abort(404)
    return render_template("order_detail.html", head=head, items=items)


# ----------------------------------------------------------------------
# 统计
# ----------------------------------------------------------------------
@app.route("/stats")
@perm_required("stats.view")
def stats():
    with session_scope() as s:
        by_category = services.category_summary(s)
        by_supplier = services.supplier_summary(s)
        by_type = services.order_type_summary(s)
        lows = services.low_stock_products(s, limit=50)
    return render_template("stats.html", by_category=by_category, by_supplier=by_supplier,
                           by_type=by_type, lows=lows)


# ----------------------------------------------------------------------
# 语义检索（SeekDB）
# ----------------------------------------------------------------------
@app.route("/search")
@login_required
def search():
    q = request.args.get("q", "").strip()
    hits, rows = [], []
    if q:
        hits = semantic_search(q, top_k=10)
        if hits:
            order = {h["product_id"]: h for h in hits}
            ids = list(order.keys())
            placeholders = ", ".join(f":i{i}" for i in range(len(ids)))
            sql = [
                "SELECT p.id, p.name, p.price, p.stock, p.warn_stock, p.status, p.description,",
                "       c.name AS category_name, s.name AS supplier_name",
                "FROM product p",
                "JOIN category c ON c.id = p.category_id",
                "LEFT JOIN supplier s ON s.id = p.supplier_id",
                f"WHERE p.id IN ({placeholders})",
            ]
            # 权限过滤与业务过滤一律回表完成：下架商品不对普通用户展示
            if g.user["role"] == "viewer":
                sql.append("AND p.status = 'on_sale'")
            with session_scope() as s:
                hits_rows = s.execute(
                    text(" ".join(sql)),
                    {f"i{i}": pid for i, pid in enumerate(ids)},
                ).mappings().all()
            for r in hits_rows:
                row = dict(r)
                row["score"] = order[row["id"]]["score"]
                row["matched_text"] = order[row["id"]]["document"]
                rows.append(row)
            rows.sort(key=lambda r: r["score"], reverse=True)
    return render_template("search.html", q=q, rows=rows, raw_hit_count=len(hits))


@app.route("/api/product/<int:pid>")
@login_required
def api_product(pid):
    sql = "SELECT id, name, price, stock FROM product WHERE id = :id"
    if g.user["role"] == "viewer":
        sql += " AND status = 'on_sale'"
    with engine.connect() as conn:
        row = conn.execute(text(sql), {"id": pid}).mappings().first()
    return jsonify(dict(row) if row else {})


# ----------------------------------------------------------------------
# 用户管理
# ----------------------------------------------------------------------
@app.route("/users", methods=["GET", "POST"])
@perm_required("user.manage")
def users():
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        role = request.form.get("role") or "viewer"
        real_name = (request.form.get("real_name") or "").strip() or None
        try:
            if not username:
                raise BusinessError("用户名不能为空")
            if len(password) < 6:
                raise BusinessError("密码长度不能少于 6 位")
            if role not in ROLE_LABELS:
                raise BusinessError("角色不合法")
            with session_scope() as s:
                if s.execute(text("SELECT 1 FROM app_user WHERE username = :u"),
                             {"u": username}).first():
                    raise BusinessError("用户名已存在")
                s.execute(
                    text("INSERT INTO app_user (username, password_hash, role, real_name) "
                         "VALUES (:u, :p, :r, :n)"),
                    {"u": username, "p": generate_password_hash(password),
                     "r": role, "n": real_name},
                )
            flash(f"用户 {username} 已创建", "success")
        except BusinessError as e:
            flash(str(e), "error")
        return redirect(url_for("users"))

    with session_scope() as s:
        rows = s.execute(
            text("SELECT id, username, role, real_name, is_active, created_at "
                 "FROM app_user ORDER BY id")
        ).mappings().all()
    return render_template("users.html", rows=rows)


@app.route("/users/<int:uid>/toggle", methods=["POST"])
@perm_required("user.manage")
def user_toggle(uid):
    if uid == g.user["id"]:
        flash("不能停用当前登录账号", "error")
        return redirect(url_for("users"))
    with session_scope() as s:
        s.execute(text("UPDATE app_user SET is_active = 1 - is_active WHERE id = :id"), {"id": uid})
    flash("账号状态已更新", "success")
    return redirect(url_for("users"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
