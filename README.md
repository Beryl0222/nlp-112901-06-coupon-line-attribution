# 商户券规则、套餐描述与结算凭证

本资料包使用合成记录。包内的名称、编号、判定规则和回执只用于本地资料交流。原件文字以 UTF-8 保存，中文与其他语言内容可在同一资料包出现。

`materials/inbox.json` 是版本 1 的来件包。每条记录含包内唯一 `id`、资料种类 `kind`、提供方或业务归档范围 `namespace`、接收顺序 `received_order`、标题 `title`、正文 `text` 和原件提供的包内引用 `references`。接收顺序可以不同于正文载明的业务时间。包内编号和引用用于定位来件。正文里的同号对象与别名仍按各自来源区分。正文包含来件方原话及其陈述的业务时间和条件，换行是原文内容的一部分。

此包包含`redemption`（如酒店核销 R1）、`payment`（如支付订单 P1）、`offer`（如酒店套餐说明）、`refund`（如退票通知）、`rule`（如文旅券发布）等资料。引用可以指向同时归档或随后补录的来件。

运行环境为 Python 3.11.2，使用标准库。运行以下命令可以浏览资料索引、查看原文和核对资料引用。

```bash
python3 inspect_inputs.py materials/inbox.json
python3 inspect_inputs.py materials/inbox.json --record r08
python3 -m unittest discover -s tests -v
```
