"""初始化数据库：建库 -> 建表 -> 灌演示数据 -> 重建 SeekDB 向量索引。

用法：
    python init_db.py
注意：会删除并重建 shop_inventory 库中的业务表。
"""
import sys
from decimal import Decimal
from pathlib import Path

import pymysql
from sqlalchemy import select, text
from sqlalchemy.orm import joinedload
from werkzeug.security import generate_password_hash

import services
import search
from config import Config
from db import engine, session_scope
from models import Category, Product, Supplier

BASE_DIR = Path(__file__).resolve().parent
SCHEMA_FILE = BASE_DIR / "sql" / "schema.sql"

CATEGORIES = ["数码配件", "家居日用", "文具办公", "食品饮料"]
SUPPLIERS = [
    ("晨光文具批发", "王经理", "13800000001", "市东批发市场 A12"),
    ("优选家居供应链", "李女士", "13800000002", "市南仓储中心 3 号库"),
    ("数码前线贸易", "陈先生", "13800000003", "科技园 B 座 802"),
    ("鲜享食品商行", "赵师傅", "13800000004", "农贸城冷链区"),
]
PRODUCTS = [
    # 名称, 类别, 供应商, 售价, 成本, 库存, 预警值, 状态, 描述
    ("便携护眼小台灯", "数码配件", "数码前线贸易", "59.90", "32.00", 42, 10, "on_sale",
     "USB 充电三档调光护眼台灯，可夹可立，小巧不占地方，适合宿舍书桌、床头夜间看书使用"),
    ("静音无线蓝牙鼠标", "数码配件", "数码前线贸易", "45.00", "24.00", 60, 15, "on_sale",
     "2.4G 无线连接，静音按键，人体工学握感，办公家用皆宜，一节电池可用半年"),
    ("65W 氮化镓快充充电器", "数码配件", "数码前线贸易", "129.00", "78.00", 8, 12, "on_sale",
     "双口 Type-C 快充头，折叠插脚，出差旅行便携，可为笔记本和手机同时供电"),
    ("Type-C 编织数据线 1.5 米", "数码配件", "数码前线贸易", "19.90", "8.50", 120, 30, "on_sale",
     "尼龙编织耐弯折，支持 100W 快充与数据传输，适用安卓手机与笔记本"),
    ("316 不锈钢保温杯 500ml", "家居日用", "优选家居供应链", "89.00", "46.00", 35, 10, "on_sale",
     "316 食品级不锈钢内胆，保温 12 小时，带提绳，通勤上课随身携带"),
    ("可折叠收纳箱 60L", "家居日用", "优选家居供应链", "39.90", "19.00", 5, 10, "on_sale",
     "加厚牛津布，可折叠节省空间，适合宿舍、出租屋收纳衣物与杂物"),
    ("纯棉四件套 1.5 米床", "家居日用", "优选家居供应链", "169.00", "95.00", 18, 8, "on_sale",
     "全棉斜纹布料，亲肤透气，适用于单人床与宿舍床铺"),
    ("护眼阅读灯暖光灯泡", "家居日用", "优选家居供应链", "25.00", "12.00", 0, 10, "on_sale",
     "E27 螺口暖光灯泡，显色指数高，适合台灯与卧室阅读照明"),
    ("中性笔 0.5mm 黑色 12 支装", "文具办公", "晨光文具批发", "12.80", "6.40", 200, 40, "on_sale",
     "速干墨水书写顺滑，考试刷题办公签字通用，学生常用耗材"),
    ("A4 螺旋笔记本 100 页", "文具办公", "晨光文具批发", "9.90", "4.20", 150, 30, "on_sale",
     "加厚纸张不透墨，线圈可 360 度翻折，课堂笔记与会议记录"),
    ("桌面文件收纳架", "文具办公", "晨光文具批发", "32.00", "16.00", 25, 10, "on_sale",
     "多层抽屉式文件架，分类收纳 A4 文件与票据，保持桌面整洁"),
    ("每日坚果混合装 25 包", "食品饮料", "鲜享食品商行", "69.90", "42.00", 40, 15, "on_sale",
     "独立小包装，含巴旦木腰果核桃，送朋友长辈的健康零食礼盒"),
    ("冷萃速溶咖啡 30 条", "食品饮料", "鲜享食品商行", "49.00", "26.00", 3, 12, "on_sale",
     "冷水即溶，微糖顺滑，加班提神，办公室常备"),
    ("老式大包装薯片 200g", "食品饮料", "鲜享食品商行", "15.90", "8.00", 30, 10, "off_sale",
     "经典原味膨化零食，因包装更换暂时下架"),
]


def ensure_database() -> None:
    conn = pymysql.connect(
        host=Config.DB_HOST, port=Config.DB_PORT, user=Config.DB_USER,
        password=Config.DB_PASSWORD, charset="utf8mb4", autocommit=True,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{Config.DB_NAME}` "
                "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
    finally:
        conn.close()


def run_schema() -> None:
    raw = SCHEMA_FILE.read_text(encoding="utf-8")
    lines = [ln for ln in raw.splitlines() if not ln.strip().startswith("--")]
    statements = [s.strip() for s in "\n".join(lines).split(";") if s.strip()]
    with engine.begin() as conn:
        for stmt in statements:
            conn.execute(text(stmt))
    print(f"[1/4] 建表完成，共执行 {len(statements)} 条 DDL")


def seed() -> None:
    with session_scope() as s:
        users = [
            ("admin", "admin123", "admin", "林管理员"),
            ("operator", "op123456", "operator", "周仓管"),
            ("viewer", "view123", "viewer", "吴同学"),
        ]
        for username, pwd, role, real_name in users:
            s.execute(
                text("INSERT INTO app_user (username, password_hash, role, real_name) "
                     "VALUES (:u, :p, :r, :n)"),
                {"u": username, "p": generate_password_hash(pwd), "r": role, "n": real_name},
            )

        cat_map = {}
        for name in CATEGORIES:
            cat = Category(name=name)
            s.add(cat)
            s.flush()
            cat_map[name] = cat.id

        sup_map = {}
        for name, contact, phone, address in SUPPLIERS:
            sup = Supplier(name=name, contact=contact, phone=phone, address=address)
            s.add(sup)
            s.flush()
            sup_map[name] = sup.id

        for (name, cat, sup, price, cost, stock, warn, status, desc) in PRODUCTS:
            s.add(Product(
                name=name, category_id=cat_map[cat], supplier_id=sup_map[sup],
                price=Decimal(price), cost=Decimal(cost), stock=stock,
                warn_stock=warn, status=status, description=desc,
            ))
    print(f"[2/4] 演示数据写入完成：{len(users)} 个账号、{len(CATEGORIES)} 个类别、"
          f"{len(SUPPLIERS)} 个供应商、{len(PRODUCTS)} 个商品")


def seed_orders() -> None:
    """通过业务服务生成示范单据，保证库存与单据同源。"""
    with session_scope() as s:
        operator_id = s.execute(
            text("SELECT id FROM app_user WHERE username = 'operator'")
        ).scalar_one()
        lamp_id = s.execute(
            text("SELECT id FROM product WHERE name = '便携护眼小台灯'")
        ).scalar_one()
        pen_id = s.execute(
            text("SELECT id FROM product WHERE name = '中性笔 0.5mm 黑色 12 支装'")
        ).scalar_one()
        services.create_stock_order(
            s, operator_id, "in",
            [{"product_id": lamp_id, "quantity": 10, "unit_price": "32.00"},
             {"product_id": pen_id, "quantity": 50, "unit_price": "6.40"}],
            "期初采购入库",
        )
        services.create_stock_order(
            s, operator_id, "out",
            [{"product_id": lamp_id, "quantity": 2, "unit_price": "59.90"}],
            "门店零售出库",
        )
    print("[3/4] 示范出入库单据生成完成")


def build_index() -> None:
    with session_scope() as s:
        stmt = (
            select(Product)
            .options(joinedload(Product.category), joinedload(Product.supplier))
            .order_by(Product.id)
        )
        products = s.scalars(stmt).unique().all()
        count = search.rebuild(products)
    print(f"[4/4] SeekDB 向量索引重建完成，共 {count} 条（集合 product_semantic）")


def main() -> None:
    print(f"目标数据库：{Config.DB_USER}@{Config.DB_HOST}:{Config.DB_PORT}/{Config.DB_NAME}")
    print(f"SeekDB 数据目录：{Config.SEEKDB_PATH}")
    ensure_database()
    run_schema()
    seed()
    seed_orders()
    build_index()
    print("\n初始化完成。启动命令：python app.py")
    print("登录账号：admin/admin123、operator/op123456、viewer/view123")


if __name__ == "__main__":
    try:
        main()
    except pymysql.err.OperationalError as e:
        print(f"数据库连接失败：{e}\n请检查 .env 中的 DB_USER / DB_PASSWORD 是否正确，"
              f"并确认 MySQL 服务已启动。")
        sys.exit(1)
