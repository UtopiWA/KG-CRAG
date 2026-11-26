## Why

首轮检索已经覆盖问题时，结构化生成失败也需要受控恢复。语义校验后若重写失败，当前执行丢失首稿中仍可核实的结论。

## What Changes

- 首次结构化输出不合法时，可用同一证据和剩余预算修复一次。
- 同一证据上的重写失败时，保留上次检查通过的可单独核实结论和引用。无法定位的语义错误不能据此放行。

## Capabilities

### Modified Capabilities

- `grounded-reflection-web-fallback`：同上下文内的结构修复与安全保守回退。
