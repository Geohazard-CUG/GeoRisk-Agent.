# GeoRisk-Agent 离线 / 客户内网 Docker Compose 部署指南

本部署包不依赖 Mac mini 或 Cloudflare Tunnel，可在任意安装 Docker 的 Linux / macOS / Windows 演示本或客户内网服务器上 3 分钟一键拉起完整 GeoRisk 系统（含 Python 空间与风险评价内核、无向量库知识库、Tesseract 中英扫描件 OCR、LibreOffice Word→PDF 导出、多账号登录与 RBAC 隔离）。

## 一、三步启动

```bash
# 1. 复制环境变量并填入 DeepSeek（及可选 VLM）API Key
cp .env.example .env
# 编辑 .env 填入 DEEPSEEK_API_KEY=...

# 2. 构建并后台启动服务
docker compose up -d --build

# 3. 初始化管理员与演示账号（如首次部署）
docker compose exec georisk ./scripts/manage-users.sh add admin --role admin
```

启动完成后浏览器访问 `http://<服务器IP>:18780` 即可登录使用；若需自动 HTTPS 反向代理（有域名），执行：

```bash
docker compose --profile https up -d
```

## 二、数据持久化（PostgreSQL + PostGIS）与真实数据导入

- **PostgreSQL 16 + PostGIS 3.4（`postgres` 容器 + `pg_data` 卷）**：默认自动启用，持久化存储知识库全文检索表（`kb_documents` / `kb_chunks` + GIN `tsvector` 索引）、研究区元数据与空间边界（`projects` + `geom`）、地图 ROI 与同步事件（`project_rois` / `map_events`）、多版本成果台账（`artifacts` / `artifact_versions`）与 InSAR 专家复核台账（`landslide_reviews`）；
- `./data`：挂载为 `/app/data`，持久化保存原始栅格/矢量文件、知识库原文档目录树与成果不可变二进制快照；
- `./.dsh`：持久化保存账号凭据、会话历史、费用配置与模型配置；
- **导入真实数据**：登录网页后点击左上角研究区管理即可直接上传 GeoTIFF 栅格与 GeoJSON / Shapefile（`.zip`）/ KML / KMZ 矢量；知识库页面可直接批量上传文本或扫描版 PDF / Word / Markdown 规范与项目资料。

## 三、离线镜像迁移（客户无外网现场）

```bash
# 在有网机器构建并导出应用与 PostgreSQL/PostGIS 镜像
docker compose build
docker pull postgis/postgis:16-3.4-alpine
docker save georisk-agent:0.1.0 postgis/postgis:16-3.4-alpine | gzip > georisk-bundle-0.1.0.tar.gz

# 拷贝到客户离线机器导入并启动
gunzip -c georisk-bundle-0.1.0.tar.gz | docker load
docker compose up -d --no-build
```
