# 电梯安全监察调度服务

接收电梯档案、维保计划与故障处置请求，分配可过期的安全监察租约并核对回执。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

## 救援检索与报修接续

值守员按电梯编号、报困时间窗口和原派发号检索候选救援（`GET /api/rescue/search`），检索只做严格字段匹配，地址相同、报困时间接近或到场区间重叠都不会串挂另一台梯或另一场救援。一次事故的多个报送来源各有独立报送编号（R1/R2…），可通过 `GET /api/rescue/events/{事件编号}` 回查；站点经 `POST /api/rescue/reports` 补报时可更正同事件误填的派发号，权威值覆盖、旧号留痕，旧号检索会带 `派发号冲突` 标记。

复访必须从报修单接续：`POST /api/repairs/{报修id}/followups` 校验与上报原件绑定的同次事件认领凭据，重复提交按回执幂等返回；只有搜索结果、没有上报原件的旧认领在确认与重送环节一律拒绝。确认 `POST /api/followups/{id}/confirm` 只接受能同时证实设备、报困时间及实际派往救援（如 R1）的原派发材料，仅凭误填旧号挂接补报救援返回 409 且不终结申请；救援查询不可用（`POST /api/rescue/availability` 切换）时检索与事件回查返回 503，但报修登记、补报与复访申请照常受理，无材料的申请保留为「已挂起」。`POST /api/followups/{id}/replay` 凭回执幂等重送，回查实际采用的救援、原派发号与认领时派发号，同一复访最多受理一次。确认通过后报修单写入 `关联救援`，重新打开报修即可核对救援来源。
