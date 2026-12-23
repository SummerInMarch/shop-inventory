-- =====================================================================
-- 智能商品与库存管理系统  建表脚本
-- 目标：6 张业务表 + 外键 + 检查约束 + 唯一约束 + 索引
-- 说明：SeekDB 只负责商品文本向量检索，业务数据全部落在 MySQL，
--       二者通过 product.id 关联（product_semantic 集合的 id = product.id）
-- =====================================================================

CREATE DATABASE IF NOT EXISTS shop_inventory
    DEFAULT CHARACTER SET utf8mb4
    COLLATE utf8mb4_unicode_ci;

USE shop_inventory;

-- 依赖顺序：先删子表再删父表
DROP TABLE IF EXISTS stock_order_item;
DROP TABLE IF EXISTS stock_order;
DROP TABLE IF EXISTS product;
DROP TABLE IF EXISTS supplier;
DROP TABLE IF EXISTS category;
DROP TABLE IF EXISTS app_user;

-- 1. 用户表：承担登录与角色权限
CREATE TABLE app_user (
    id            INT AUTO_INCREMENT PRIMARY KEY,
    username      VARCHAR(50)  NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role          ENUM('admin', 'operator', 'viewer') NOT NULL,
    real_name     VARCHAR(50)  NULL,
    is_active     TINYINT(1)   NOT NULL DEFAULT 1,
    created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_user_username (username),
    CONSTRAINT ck_user_role CHECK (role IN ('admin', 'operator', 'viewer'))
) ENGINE = InnoDB COMMENT '系统用户（管理员 / 仓库操作员 / 普通查询用户）';

-- 2. 商品类别表：自关联，支持父类别
CREATE TABLE category (
    id         INT AUTO_INCREMENT PRIMARY KEY,
    name       VARCHAR(50) NOT NULL,
    parent_id  INT         NULL,
    created_at DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_category_name (name),
    CONSTRAINT fk_category_parent FOREIGN KEY (parent_id) REFERENCES category (id) ON DELETE SET NULL
) ENGINE = InnoDB COMMENT '商品类别';

-- 3. 供应商表
CREATE TABLE supplier (
    id         INT AUTO_INCREMENT PRIMARY KEY,
    name       VARCHAR(100) NOT NULL,
    contact    VARCHAR(50)  NULL,
    phone      VARCHAR(30)  NULL,
    address    VARCHAR(200) NULL,
    created_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_supplier_name (name)
) ENGINE = InnoDB COMMENT '供应商';

-- 4. 商品表：价格/库存非负由 CHECK 兜底，防止绕过前端写入非法值
CREATE TABLE product (
    id          INT AUTO_INCREMENT PRIMARY KEY,
    name        VARCHAR(100)   NOT NULL,
    category_id INT            NOT NULL,
    supplier_id INT            NULL,
    price       DECIMAL(10, 2) NOT NULL,
    cost        DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
    stock       INT            NOT NULL DEFAULT 0,
    warn_stock  INT            NOT NULL DEFAULT 10,
    status      ENUM('on_sale', 'off_sale') NOT NULL DEFAULT 'on_sale',
    description VARCHAR(500)   NOT NULL DEFAULT '',
    image_url   VARCHAR(255)   NULL,
    created_at  DATETIME       NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at  DATETIME       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    KEY idx_product_name (name),
    KEY idx_product_category (category_id),
    KEY idx_product_status (status),
    CONSTRAINT fk_product_category FOREIGN KEY (category_id) REFERENCES category (id),
    CONSTRAINT fk_product_supplier FOREIGN KEY (supplier_id) REFERENCES supplier (id) ON DELETE SET NULL,
    CONSTRAINT ck_product_price CHECK (price >= 0),
    CONSTRAINT ck_product_cost CHECK (cost >= 0),
    CONSTRAINT ck_product_stock CHECK (stock >= 0),
    CONSTRAINT ck_product_warn CHECK (warn_stock >= 0)
) ENGINE = InnoDB COMMENT '商品（库存为当前结存数量）';

-- 5. 出入库单表：一次业务操作生成一张单据
CREATE TABLE stock_order (
    id           INT AUTO_INCREMENT PRIMARY KEY,
    order_no     VARCHAR(32)    NOT NULL,
    order_type   ENUM('in', 'out', 'return') NOT NULL,
    operator_id  INT            NOT NULL,
    remark       VARCHAR(200)   NULL,
    total_amount DECIMAL(12, 2) NOT NULL DEFAULT 0.00,
    created_at   DATETIME       NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_order_no (order_no),
    KEY idx_order_time (created_at),
    KEY idx_order_type (order_type),
    KEY idx_order_operator (operator_id),
    CONSTRAINT fk_order_user FOREIGN KEY (operator_id) REFERENCES app_user (id),
    CONSTRAINT ck_order_amount CHECK (total_amount >= 0)
) ENGINE = InnoDB COMMENT '出入库单据（in 采购入库 / out 销售出库 / return 退货入库）';

-- 6. 出入库明细表：同一单据同一商品只允许一条，防止重复录入
CREATE TABLE stock_order_item (
    id         INT AUTO_INCREMENT PRIMARY KEY,
    order_id   INT            NOT NULL,
    product_id INT            NOT NULL,
    quantity   INT            NOT NULL,
    unit_price DECIMAL(10, 2) NOT NULL,
    UNIQUE KEY uk_order_product (order_id, product_id),
    KEY idx_item_product (product_id),
    CONSTRAINT fk_item_order FOREIGN KEY (order_id) REFERENCES stock_order (id) ON DELETE CASCADE,
    CONSTRAINT fk_item_product FOREIGN KEY (product_id) REFERENCES product (id),
    CONSTRAINT ck_item_qty CHECK (quantity > 0),
    CONSTRAINT ck_item_price CHECK (unit_price >= 0)
) ENGINE = InnoDB COMMENT '出入库明细';
