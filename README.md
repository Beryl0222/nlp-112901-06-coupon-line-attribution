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

## 券规则、套餐与结算追查工具

`voucher/` 把来件原文解析为结构化规则与承诺，按订单认定价款和权益，并为柜员和结算员提供视图。解析只依据原文明确说法：识别不了的分句进入 `unparsed`，适用范围未确认的商户承诺标为待核，自担承诺不自动占用活动补贴。

```bash
python3 -m voucher materials/inbox.json rules      # 规则结构: 门槛/单位/排除/承担/上下级
python3 -m voucher materials/inbox.json offers     # 套餐与承诺: 可另购项目、待核范围
python3 -m voucher materials/inbox.json orders     # 订单列表
python3 -m voucher materials/inbox.json settle P1  # 结算认定: 计价额、补贴归属、退款影响
python3 -m voucher materials/inbox.json teller P1  # 柜员视图: 剩余权益、不明费用找谁确认
python3 -m voucher materials/inbox.json trace P1   # 追索视图: 差额→券版本/原文/凭证/待核份额
```

认定原则：已领券按领取时（以来件接收序衡量）的有效规则与承诺认定；可另购项目不计入套餐原价，条款排除的费用不计入门槛计价额；同一费用类别只归属一家商户；任何一项实际费用的补贴不超过自己那份可计价金额；部分退款先辨明撤销的服务由哪家归还，再按条款复核满额门槛；拆分无法确定时说明缺哪项证据，已可独立确认的部分继续走账。
