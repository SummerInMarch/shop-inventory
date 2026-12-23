# 智能商品与库存管理系统（MySQL + SeekDB）

面向小型商店 / 仓库的商品与库存管理系统。业务数据（商品、供应商、出入库单据、用户权限）全部存放在
MySQL，检索层使用 SeekDB 的向量能力，用自然语言描述需求即可找到相似商品，检索结果再回到 MySQL
补齐价格、分类、库存等结构化信息。

## 1. 环境要求

- Windows / macOS / Linux，Python 3.10 及以上
- MySQL 8.0 已启动（本机默认 `127.0.0.1:3306`）
- 可联网（首次运行 SeekDB 会下载 Embedding 模型）

## 2. 安装与配置

```bash
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env            # Linux/macOS: cp .env.example .env
```

编辑 `.env`，至少填写本机 MySQL 账号密码：

```
DB_HOST=127.0.0.1
DB_PORT=3306
DB_USER=root
DB_PASSWORD=你的MySQL密码
DB_NAME=shop_inventory
SEEKDB_PATH=C:\Users\Public\shop_inventory_seekdb
```

> `SEEKDB_PATH` 必须是**纯 ASCII 路径**。SeekDB 嵌入式引擎无法打开含中文的目录，
> 放在中文目录下会报 `seekdb_open failed: code=-1`。

## 3. 初始化数据库

```bash
python init_db.py
```

该脚本会：建库 → 执行 `sql/schema.sql` 建表 → 写入演示数据 → 用业务服务生成两张示范单据 →
重建 SeekDB 向量索引。**注意：会先 DROP 再重建业务表。**

## 4. 启动

```bash
python app.py
```

浏览器访问 http://127.0.0.1:5000

| 账号 | 密码 | 角色 | 权限 |
| --- | --- | --- | --- |
| admin | admin123 | 系统管理员 | 商品/供应商/用户维护、出入库、全部查询统计 |
| operator | op123456 | 仓库操作员 | 出入库作业、单据查询、统计报表 |
| viewer | view123 | 普通查询用户 | 仅查看在售商品、使用智能检索 |

## 5. 验收自检

```bash
python verify.py
```

覆盖 5 类用例：权限控制、正常出入库流程、非法输入、异常回滚、语义检索与索引同步，
逐条输出 PASS/FAIL。

## 6. 目录结构

```
shop_inventory/
├─ app.py              Flask 路由、登录鉴权、权限装饰器、页面渲染
├─ services.py         业务服务层：出入库事务、校验、JOIN/聚合查询
├─ models.py           SQLAlchemy ORM 模型（与 schema.sql 对应）
├─ search.py           SeekDB 语义检索封装（upsert / delete / query）
├─ db.py               引擎与会话（session_scope 事务边界）
├─ config.py           .env 配置读取
├─ init_db.py          建库建表 + 演示数据 + 索引重建
├─ verify.py           自动化验收用例
├─ sql/schema.sql      6 张业务表：主键、外键、CHECK、唯一约束、索引
├─ templates/          Jinja2 页面
├─ static/style.css    样式
└─ requirements.txt
```

## 7. 数据库设计

| 表 | 作用 | 关键约束 |
| --- | --- | --- |
| `app_user` | 用户与角色 | `username` 唯一，`role` 限定 admin/operator/viewer |
| `category` | 商品类别 | `name` 唯一，`parent_id` 自关联 |
| `supplier` | 供应商 | `name` 唯一 |
| `product` | 商品与结存库存 | 外键指向类别/供应商；`price>=0`、`stock>=0` CHECK；名称/类别/状态索引 |
| `stock_order` | 出入库单据 | `order_no` 唯一；外键指向操作员；类型/时间索引 |
| `stock_order_item` | 单据明细 | `(order_id, product_id)` 唯一防重；`quantity>0`；外键级联删除 |

一致性保障：

- 一次出入库 = 一个事务：写 `stock_order` → 写 `stock_order_item` → `UPDATE product.stock`，
  任一步失败整体回滚；
- 出库前对商品行加 `SELECT ... FOR UPDATE` 行锁并按主键升序加锁，避免并发扣减出现负库存与死锁；
- 库存只允许通过单据变更，商品编辑页的库存字段为只读；
- 已有单据的商品禁止删除，只能下架，保证历史单据可追溯。

## 8. 智能检索与业务数据的关联

1. 商品新增 / 修改时，把「名称 + 类别 + 供应商 + 描述」写入 SeekDB 集合 `product_semantic`，
   `id` 直接复用 `product.id`；
2. 用户提交自然语言查询 → 向量化 → 相似度 Top-K 候选 ID + 分数；
3. 用候选 ID 回 MySQL 做 JOIN 查询，按角色过滤（普通用户仅能看到在售商品），
   展示价格、类别、库存、状态等结构化字段；
4. 商品删除时同步删除向量，避免检索到已失效商品。
