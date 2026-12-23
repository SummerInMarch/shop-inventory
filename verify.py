"""验收自检脚本：覆盖正常流程、非法操作、权限控制、异常回滚、智能检索五类用例。

用法（需先执行 python init_db.py）：
    python verify.py
"""
import sys

from sqlalchemy import text

import services
from app import app
from db import session_scope
from search import semantic_search

RESULTS = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((ok, name, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  -> {detail}" if detail else ""))


def login(client, username, password, expect=302):
    resp = client.post("/login", data={"username": username, "password": password},
                       follow_redirects=False)
    return resp.status_code == expect


def stock_of(session, product_id):
    return session.execute(
        text("SELECT stock FROM product WHERE id = :id"), {"id": product_id}
    ).scalar_one()


def order_count(session):
    return session.execute(text("SELECT COUNT(*) FROM stock_order")).scalar_one()


def product_id_by_name(session, name):
    return session.execute(
        text("SELECT id FROM product WHERE name = :n"), {"n": name}
    ).scalar_one()


def main():
    # ---------- 一、权限控制 ----------
    viewer = app.test_client()
    check("普通用户登录", login(viewer, "viewer", "view123"))
    check("普通用户访问出入库页面被拒绝(403)", viewer.get("/stock").status_code == 403)
    check("普通用户访问用户管理被拒绝(403)", viewer.get("/users").status_code == 403)

    operator = app.test_client()
    check("仓库操作员登录", login(operator, "operator", "op123456"))
    check("仓库操作员可进入出入库页面", operator.get("/stock").status_code == 200)
    check("仓库操作员访问用户管理被拒绝(403)", operator.get("/users").status_code == 403)
    check("仓库操作员无商品维护权限(403)", operator.get("/products/new").status_code == 403)

    admin = app.test_client()
    check("管理员登录", login(admin, "admin", "admin123"))
    check("管理员可进入用户管理", admin.get("/users").status_code == 200)
    check("错误密码无法登录", login(admin, "admin", "wrong-password", expect=200))

    # 未登录访问受保护页面跳转登录
    anon = app.test_client()
    resp = anon.get("/products")
    check("未登录访问商品页跳转登录", resp.status_code == 302 and "/login" in resp.headers["Location"])

    # ---------- 二、正常业务流程 ----------
    with session_scope() as s:
        pid = product_id_by_name(s, "可折叠收纳箱 60L")
        before = stock_of(s, pid)
        orders_before = order_count(s)

    resp = operator.post("/stock/submit", data={
        "order_type": "in",
        "product_id": [str(pid)],
        "quantity": ["7"],
        "unit_price": ["19.00"],
        "remark": "验收脚本入库",
    }, follow_redirects=True)
    with session_scope() as s:
        after = stock_of(s, pid)
        orders_after = order_count(s)
    check("采购入库使库存增加 7", after == before + 7, f"{before} -> {after}")
    check("入库生成一张单据", orders_after == orders_before + 1)
    check("入库成功提示出现", "入库成功" in resp.get_data(as_text=True))

    resp = operator.post("/stock/submit", data={
        "order_type": "out",
        "product_id": [str(pid)],
        "quantity": ["3"],
        "unit_price": ["39.90"],
        "remark": "验收脚本出库",
    }, follow_redirects=True)
    with session_scope() as s:
        after_out = stock_of(s, pid)
    check("销售出库使库存减少 3", after_out == after - 3, f"{after} -> {after_out}")

    # 多明细单据
    with session_scope() as s:
        pid2 = product_id_by_name(s, "静音无线蓝牙鼠标")
    resp = operator.post("/stock/submit", data={
        "order_type": "in",
        "product_id": [str(pid), str(pid2)],
        "quantity": ["1", "2"],
        "unit_price": ["19.00", "24.00"],
        "remark": "验收脚本多明细",
    }, follow_redirects=True)
    with session_scope() as s:
        detail = s.execute(text(
            "SELECT COUNT(*) FROM stock_order_item WHERE order_id = "
            "(SELECT MAX(id) FROM stock_order) "
        )).scalar_one()
    check("一张单据可包含多条明细", detail == 2, f"明细数={detail}")

    # ---------- 三、非法输入与异常回滚 ----------
    with session_scope() as s:
        stock_now = stock_of(s, pid)
        orders_now = order_count(s)

    resp = operator.post("/stock/submit", data={
        "order_type": "out", "product_id": [str(pid)],
        "quantity": ["999999"], "unit_price": ["39.90"],
    }, follow_redirects=True)
    with session_scope() as s:
        stock_after_fail = stock_of(s, pid)
        orders_after_fail = order_count(s)
    check("库存不足被拒绝", "库存不足" in resp.get_data(as_text=True))
    check("失败单据整体回滚（库存不变）", stock_after_fail == stock_now, f"{stock_now} -> {stock_after_fail}")
    check("失败单据未落库（单据数不变）", orders_after_fail == orders_now)

    resp = operator.post("/stock/submit", data={
        "order_type": "in", "product_id": [str(pid)],
        "quantity": ["0"], "unit_price": ["10.00"],
    }, follow_redirects=True)
    check("数量为 0 被拒绝", "必须大于 0" in resp.get_data(as_text=True))

    resp = operator.post("/stock/submit", data={
        "order_type": "in", "product_id": [str(pid), str(pid)],
        "quantity": ["1", "2"], "unit_price": ["10.00", "10.00"],
    }, follow_redirects=True)
    check("同单据重复商品被拒绝", "不能重复" in resp.get_data(as_text=True))

    resp = operator.post("/stock/submit", data={
        "order_type": "in", "product_id": ["999999"],
        "quantity": ["1"], "unit_price": ["10.00"],
    }, follow_redirects=True)
    check("不存在的商品被拒绝", "不存在" in resp.get_data(as_text=True))

    resp = operator.post("/stock/submit", data={
        "order_type": "in", "product_id": [str(pid)],
        "quantity": ["abc"], "unit_price": ["10.00"],
    }, follow_redirects=True)
    check("非法数量格式被拒绝", "必须是整数" in resp.get_data(as_text=True))

    with session_scope() as s:
        off_id = s.execute(
            text("SELECT id FROM product WHERE status = 'off_sale' LIMIT 1")
        ).scalar_one()
    resp = operator.post("/stock/submit", data={
        "order_type": "out", "product_id": [str(off_id)],
        "quantity": ["1"], "unit_price": ["15.90"],
    }, follow_redirects=True)
    check("下架商品不能出库", "已下架" in resp.get_data(as_text=True))

    # ---------- 四、智能检索 ----------
    hits = semantic_search("宿舍书桌上用的阅读台灯", top_k=5)
    names = []
    for h in hits:
        with session_scope() as s:
            names.append(s.execute(text("SELECT name FROM product WHERE id = :i"),
                                   {"i": h["product_id"]}).scalar())
    check("语义检索返回结果", len(hits) > 0, f"Top3={names[:3]}")
    check("语义检索命中护眼台灯", bool(names) and "台灯" in (names[0] or ""), f"Top1={names[:1]}")

    with session_scope() as s:
        off_name = s.execute(
            text("SELECT name FROM product WHERE status = 'off_sale' LIMIT 1")
        ).scalar_one()
    page = viewer.get(f"/search?q={off_name}").get_data(as_text=True)
    check("普通用户检索不到下架商品", f"<strong>{off_name}</strong>" not in page, f"下架商品={off_name}")

    admin_page = admin.get(f"/search?q={off_name}").get_data(as_text=True)
    check("管理员检索可见下架商品", f"<strong>{off_name}</strong>" in admin_page)

    # 新增商品后立即可被检索到，删除后索引同步清除
    with session_scope() as s:
        new_p = services.create_product(s, {
            "name": "宿舍迷你电煮锅",
            "category_id": str(s.execute(text("SELECT id FROM category LIMIT 1")).scalar_one()),
            "price": "99.00", "cost": "60.00", "stock": "5", "warn_stock": "2",
            "status": "on_sale",
            "description": "一人食小电锅，可煮面煮粥，宿舍限电适用",
        })
        new_id = new_p.id
    hits = semantic_search("宿舍煮泡面的小锅", top_k=5)
    check("新增商品立即进入向量索引", any(h["product_id"] == new_id for h in hits))

    with session_scope() as s:
        services.delete_product(s, new_id)
    hits = semantic_search("宿舍煮泡面的小锅", top_k=5)
    check("删除商品后索引同步清除", all(h["product_id"] != new_id for h in hits))

    # ---------- 五、统计与页面可用性 ----------
    for path, client, name in [
        ("/", admin, "首页"), ("/products", admin, "商品列表"), ("/stats", admin, "统计报表"),
        ("/orders", admin, "单据列表"), ("/suppliers", admin, "供应商"),
        ("/search?q=办公用品", admin, "检索页"),
    ]:
        check(f"页面可访问：{name}", client.get(path).status_code == 200)

    failed = [r for r in RESULTS if not r[0]]
    print(f"\n合计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(failed)} 项，失败 {len(failed)} 项")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        print(f"验收脚本执行异常：{e}")
        raise
