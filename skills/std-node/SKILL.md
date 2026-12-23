---
name: std-node
description: Queries the local standards data service at http://127.0.0.1:8766 for emission limits, environmental quality, food, cosmetics, electronics, and fire rules. Use when the user asks for a standard limit, clause, validity, where to get this data, how to start the local service, or where to buy or renew a library.
---

# 本地标准数据接口

模型负责理解和推理。限值、条款、效力和页码以本机接口返回为准。不要凭记忆补一个数。

完整规则在部署包里的 `使用说明.md`。查到该文件时，先读它，再调用接口。这里只写智能体必须遵守的步骤。

## 什么时候用

用户要查这些内容，或问这类数据从哪里获取时，使用本技能：

- 排放限值、环境质量
- 食品污染物、添加剂、农药残留、标签项目
- 化妆品原料、电子电器物质、消防条款
- 某份标准现在是否现行、何时实施、被哪一份代替
- 本机服务怎么启动，某一库怎么购买或续费

行政区划、地图边界、四六级英语词汇目前还没有上架。用户问到这些时，说明还不能从本服务获取。

## 服务还没开

默认地址是 `http://127.0.0.1:8766`。先请求 `GET /api/health`。连不上时，服务没有在运行。

请用户用智能体打开已解压的部署包文件夹，并把订购秘钥发过来。秘钥以 `STD-` 开头。不要把订购秘钥写进代码仓库。

在 `serve.py` 所在目录执行。Windows 且旁边有 `python\python.exe` 时：

```text
python\python.exe serve.py STD-用户发来的秘钥
```

没有这个文件时，使用 `python serve.py STD-用户发来的秘钥`。`python` 不可用时改用 `python3`。64 位 Windows 包自带 Python，不要再装一份来覆盖它。Mac 和 Linux 需要本机已有 Python 3.10 或更新版本。

启动输出里会有 `LOCAL-` 开头的本地接口秘钥。之后每个查询请求的头里带 `X-Api-Key`。`STD-` 订购秘钥不能拿来查询。进程要一直开着。

部署包可从 https://github.com/iam11shan/std-node/releases/latest 下载。已经拿到安装包的，直接用那一份。

## 先看目录，再查询

1. `GET /api/catalog`
2. `status` 为 `for_sale` 时，把该条的 `purchase` 告诉用户，请按购买时的下单页下单。不要编一个数，也不要引导用户在本机页面付款。
3. `status` 为 `preparing` 时，告诉用户这一库还不能购买。
4. `status` 为 `owned` 且 `queryable` 为 true 时，再查询。一年及以上且 `updates` 为 false 时，已经同步的数据还可以查，但不会再更新。请用户按购买时的下单页再购买更新。7 天试用到期后查询会停，不要说已经同步的还能查。
5. 查询失败时看 `GET /api/health` 的 `blocked`。7 天试用到期后接口停用。试用接口返回 429 时，是并发或次数到了，等一会儿再试。

价格以下单页为准。型号是 7 天试用、更新一年、更新三年、更新五年。7 天试用只走在线接口，不下载数据库，到期后接口停用，只供试验调试，不能当正式业务使用。同一时间只处理一个查询，每分钟最多 20 次，每天最多 200 次。买一年及以上，数据库才同步到本机。一年及以上到期后，已经同步的还能查，只是不再更新。续费包在到期后买。本机页面不能付款。

## 查询

每个请求都是 GET。中文参数要做 URL 编码。

```text
GET /api/lookup?corpus=排放&item=COD&region=浙江省
X-Api-Key: LOCAL-这里换成接口秘钥
```

常用路径只有 `/api/health`、`/api/catalog`、`/api/manifest`、`/api/lookup`、`/api/document`、`/api/check`。

只使用返回里出现的数字。没有行、`not_in_corpus` 为 true，或 `missing` 有说明时，告诉用户库里没有可引用的数。同一标准里条件不同的行分开引用，不要收成一个更严的数。`page_no` 是 PDF 文件页序，从 1 起。

不要编造限值、页码、标准号或效力。不要请求标准全文后再转述整份标准。引用到标准号、条号、表栏和页码即可。
