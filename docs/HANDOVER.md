# 公开告示副本的移交复核

导览员上午通过 `open-campus-notice-file`、`prepare-evidence-copy`、`issue-evidence-copy`
登记并签发公开告示副本；下午导览员的读者纪元被 `revoke-audience` 停用。档案员（接收人）
随后通过同一交付渠道 `public-notice` 取得当前资格，但他当前的可引用范围与副本签发时所依据的
原件范围只部分重叠。副本是不可拆分的冻结证明，因此移交复核按下列规则处理。

## 不变量

1. **已签发副本不随签发人停用失效。** 副本绑定的是签发当时的问题回合、原签发版次与证明摘要；
   复核沿不可变的 `editions` / `edition_contents` / `document_revisions` 按原版次重放并核对
   证明，不要求签发人当前仍有有效读者画像。
2. **接收人权限按当前纪元隔离。** 复核只校验接收人在当前业务时钟下的有效画像与渠道
   （`audiences.require`），并按其**当前** scopes（含 sponsor 命名空间）判定每份副本所需的
   全部来源范围。
3. **副本不可拆。** 一份副本的引用集合中只要存在接收人当前不具备的范围，整份副本判定为
   `scope_blocked`，不返回任何引文正文（`citations` 为空），只回传缺失范围与原版次、原编号；
   全部范围均满足时才判定 `transferred`，返回按接收人纪元重新计算引用指印的冻结引文。
4. **每份副本落一个去向。** 每次复核在 `copy_handovers` 落一条移交单，在
   `copy_handover_items` 为每份副本落一条去向记录，包含接收人（`destination`）、签发人、
   原签发版本 `original_edition` 与原公告编号 `original_notice`。
5. **按原签发版本和原编号回查，结果可回读。** `locate-copy-handover` 以
   `shelf + edition + notice_number` 回查全部去向与复核结果；`read-copy-handover` 还可按
   移交单号或副本号读取。
6. **同一移交重试不新增处置单。** 移交单以调用方提供的 `handover`（或 `handover_id` 等别名）
   为幂等键；同键同内容重试直接回读已存结果（响应 `replayed: true`），不新增移交单与去向行；
   同键不同内容返回 409 `handover_conflict`。未提供单号时按规范化内容派生稳定键。

## 动作

| 动作 | 用途 |
| --- | --- |
| `review-copy-handover` | 对一批已签发副本执行移交复核并落单（规范名；别名 `register-copy-handover`、`submit-copy-handover`、`review-evidence-copy-handover`、`review-copy-handoff`、`review-evidence-copy`、`review-copy-transfer`、`transfer-evidence-copy` 等） |
| `read-copy-handover` | 按 `handover` 单号回读整单结果；按 `copy` 回读单份去向（别名 `inspect-copy-handover`、`get-copy-handover`、`read-copy-destination`） |
| `locate-copy-handover` | 按 `edition` + `notice_number`（原签发版本 + 原编号）回查（别名 `trace-copy-destination`、`query-copy-handover`） |
| `list-copy-handovers` | 列出架上移交单，可按 `receiver` 过滤（别名 `list-copy-handover-orders`） |

复核请求的典型输入：

```json
{
  "shelf": "handover-room",
  "handover": "ho-handover-001",
  "receiver": "archivist-chen",
  "channel": "public-notice",
  "copies": ["ho-copy-28", "ho-copy-32"]
}
```

也接受单数形式 `"copy": "ho-copy-32"`，以及 `handover_id` / `order_id` / `disposition_id`、
`receiver_id` / `recipient` / `destination` / `actor` 等别名字段。

复核响应（节选）：

```json
{
  "handover_id": "ho-handover-001",
  "status": "reviewed",
  "replayed": false,
  "receiver": "archivist-chen",
  "total": 2,
  "transferred": 1,
  "blocked": 1,
  "ready": false,
  "items": [
    {
      "copy": "ho-copy-28",
      "outcome": "scope_blocked",
      "original_edition": "handover-morning",
      "original_notice": 28,
      "destination": "archivist-chen",
      "issuer": "guide-lin",
      "required_scopes": ["campus-archive", "published"],
      "missing_scopes": ["campus-archive"],
      "citations": []
    },
    {
      "copy": "ho-copy-32",
      "outcome": "transferred",
      "original_edition": "handover-morning",
      "original_notice": 32,
      "missing_scopes": [],
      "citations": [{"document": "ho-b32", "edition": "handover-morning",
                     "revision": "…", "heading": "…", "quotation": "…", "reference": "…"}]
    }
  ]
}
```

## 拒绝情形

- 接收人无当前有效画像：403 `profile_unavailable`；渠道不在其当前渠道集：403 `channel_denied`；
  接收人已停用或过期同样 403。
- 副本不存在：404 `copy_unknown`；仍为 `pending`：409 `copy_not_issued`；已撤回：410
  `copy_withdrawn`。
- 冻结证明无法按原版次重放核对：409 `copy_proof_mismatch`（fail-closed，不释放内容）。
- 幂等键冲突：409 `handover_conflict`；读取不存在的移交单/去向：404。

## 端到端走查

```sh
python3 -m service --db state/handover-demo.sqlite3 demo --scenario fixtures/handover-demo.json
```

该脚本在全新库上走完上午签发、下午停用、档案员部分范围获权、复核、重试幂等、
按原版本与编号回查和冲突拒绝共 22 步；测试见 `tests/test_handover.py`。
