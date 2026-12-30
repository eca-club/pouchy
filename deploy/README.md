# deploy

部署与基础设施。

- `docker/`：Dockerfile、compose，以及构建上下文里的补充文件
- `configs/`：部署期配置模板，从 `default.yaml` 起步；一个环境一个文件（`dev.yaml` / `prod.yaml`）
- 应用自己的默认配置不放这里，放 `src/` 旁边或项目根目录，别和部署配置混在一起

## 规则

- 密钥不进仓库：用环境变量或 CI secret，示例写 `.env.example`
- 改动部署方式属于影响面大的变更，PR 里写清回滚方法
