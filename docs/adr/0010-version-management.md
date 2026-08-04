# ADR-0010：版本管理基于 Git 标签与 `building`/`main` 双轨模型

项目从早期自由打 tag 转向有规则的版本管理。决定在 `main` 分支上仅由 release owner 维护正式版本标签，所有日常开发通过 PR 合入 `building`；积累并上机验证后再通过 PR 合并到 `main`，并同步 bump 版本号、更新 `CHANGELOG.md`、打附注标签。`pyproject.toml` 通过 hatch-vcs 动态读取 Git tag，避免手工维护版本号与标签不一致。

## 状态

accepted

## 决策

1. **版本真相源是 Git 标签**，且只在 `main` 上打正式标签；`building` 不打正式标签。
2. 版本号采用 `MAJOR.MINOR.PATCH`：
   - MAJOR：对外接口/协议或现场配置兼容性破坏性变更；
   - MINOR：新增功能且向下兼容；
   - PATCH：仅 bug 修复、优化、文档补齐。
3. `building` 作为日常集成线；需要给上机测试候选命名时，可打 pre-release 标签（如 `v0.5.0-rc1`），平时由 hatch-vcs 自动生成 `X.Y.Z.devN+g<hash>` 开发版本号。
4. **hotfix** 可从 `main` 最新 tag 切出最小修复分支直接合回 `main`，合并后 bump PATCH 并反向同步回 `building`。
5. 每次合并到 `main` 后，由 release owner 依据该批 PR 的最大变更级别统一 bump，写 `CHANGELOG.md`，并打附注标签。
6. 使用 `CHANGELOG.md` 记录各版本摘要；暂不开 GitHub Release。

## 理由

- 以 tag 为真相源可消除 `pyproject.toml` 与 tag 长期不一致的问题（当前 `pyproject.toml` 仍为 `0.1.0`，而 tag 已到 `v0.4.1`）。
- `building`/`main` 双轨既能保证日常开发频繁合并，又能通过上机测试把关稳定发布。
- hotfix 分支为已发布版本保留最小修复通道，避免把 `building` 上的无关改动强行带入 `main`。
- 由 release owner 统一 bump 避免多个 PR 同时修改版本号造成冲突和语义混乱。

## 后果

- 需要安装并配置 `hatch-vcs`，让 `pyproject.toml` 在构建时动态读取 tag。
- release owner 需要额外承担标签、日志、反向同步 hotfix 的职责。
- 不启用 GitHub Release，后续若要发布带附件的部署包/模型，需要再评估是否开启。
