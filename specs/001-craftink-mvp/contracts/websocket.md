# WebSocket 协议：CraftInk MVP

## 连接

- 地址：`/ws/tasks/{taskId}?since={sequence}`
- 协议：标准 WebSocket over HTTPS/WSS
- 心跳：服务端每 30s 发送 `{"type":"PING"}`，客户端需 5s 内回 `{"type":"PONG"}`
- 鉴权：URL 中携带短期 token（生成自 `/v1/auth/ws-token`），TTL 5 分钟

## 客户端发起订阅

```json
{
  "type": "SUBSCRIBE",
  "task_ids": ["uuid", "uuid"]
}
```

## 事件类型

详见 [contracts/README.md §3](./README.md)。

## 断线补齐

客户端重连后：

1. 在 URL 中携带 `since=<lastSequence>`；
2. 服务端先发送补齐事件（按 sequence 升序）；
3. 然后转为实时事件流。

## 错误帧

```json
{
  "type": "ERROR",
  "code": "AUTH_EXPIRED",
  "message": "Token expired, please refresh"
}
```

客户端处理：

- `AUTH_EXPIRED` → 重新获取 ws-token 后重连；
- `RATE_LIMITED` → 退避 5s 重连；
- `INTERNAL` → 退避 10s 重连，超过 3 次提示用户。