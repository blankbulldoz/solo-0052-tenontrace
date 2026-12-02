# 恢复演习独立部署验收报告

- 运行时间（UTC）：2026-12-02T05:09:52+00:00
- 部署方式：独立进程 `/usr/bin/python3 -m tenontrace --port 36397 --state /workspace/recovery_drill/acceptance/deploy/control.sqlite`
- 验收地址：http://127.0.0.1:36397（state=`acceptance/deploy/control.sqlite`，接收后工位库的备份部署）
- 总体结论：**全部通过 ✅**（14/14 项）

## 关键摘要

- 共用镜像 D0：`c88b89d21046838b92ef379b4d1dfb3d6b6362932ab47e700b67eb02fda0c710`
- 指定通道 `cast_night` 恢复点候选 VR（R#1，后来撤销）：`e097b785df6c8a5585c40ea28ee876e4c4825049ab6c93ae603221a7e5e642b6` → 目标新编号 **C#3**
- 同号碰撞：目标库 C#1 = VC1 `5e29ffadbadf9d6340730c7eca1e5c47fda9bd3e5f2fa000dce2987c440607a2`（白班 v1，保持不动）；R#1 = VR 落到 C#3
- 保留通道 `cast_day` 当前交付 VC2（C#2）：`0623fdff4a3c4104c5e39b9e823b20f30eaac2082626abe877f39abc028f069e`，接收后仍在第 3 代；验收中完成回退（→D0，第4代）与重新切换（→VC2，第5代）
- 恢复链回退：cast_night 以 generation=1 回退 → 第 2 代指针恢复 D0，activate/rollback 两条履历均保留；重复回退返回 409 `no_predecessor`。

## 逐项核对

| 编号 | 核对项 | 结果 |
| --- | --- | --- |
| A1 | 独立部署工作区可读，两条通道与三条封存均在 | ✅ PASS |
| B1 | 恢复后可读指针：cast_night 第1代指向恢复点撤销候选 VR，事件链完整 | ✅ PASS |
| C1 | 编号对应：台账 R#1→C#3，证书编号重铸且哈希自洽，计划标题为撤销候选链 | ✅ PASS |
| C2 | 同号异制品未被覆盖：目标 C#1 仍是 VC1（白班v1），R#1=VR 落到新编号 C#3 | ✅ PASS |
| D1 | 字节摘要：恢复后通道当前指针下载字节 = 恢复点 VR | ✅ PASS |
| D2 | 字节摘要：封存下载与恢复点/接收库/部署库 image BLOB 四方一致 | ✅ PASS |
| D3 | 字节摘要：两条通道共用的来源镜像 D0 下载与两份副本一致 | ✅ PASS |
| D4 | 字节摘要：保留通道 cast_day 的 VC1/VC2 交付字节与当前副本一致 | ✅ PASS |
| D5 | 制品可读性：恢复候选 VR 与保留候选 VC2 均为可打开、完整性正常的 SQLite 库 | ✅ PASS |
| E0 | 保留通道链未受接收影响：cast_day 第3代指针=VC2，三条履历及前驱链接完整 | ✅ PASS |
| F1 | 沿恢复链回退：cast_night 第1代→第2代恢复 D0，两条履历保留，重复/过期回退被拒 | ✅ PASS |
| F2 | 另一通道回退能力保住：cast_day 回退成功并可沿链重新切换回当前交付 VC2 | ✅ PASS |
| G1 | 控制库完整性与外键干净；回退后最终指针持久化正确 | ✅ PASS |
| G2 | 独立部署服务日志无未处理异常 | ✅ PASS |

## 证据文件

- 机器可读证据：`acceptance/evidence.json`
- 服务日志：`acceptance/server.log`
- 下载制品（字节摘要三方核对）：`recovery_drill/acceptance/downloads/`
- 编号对应台账：`received/numbering-map.json`
