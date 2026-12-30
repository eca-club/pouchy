# src

源码主目录。业务代码、模块代码都放这里。

## 规则

- 语言有强约定时改名并说明：Go 用 `cmd/` + `internal/`，Java/Kotlin 用 `src/main/java`，C# 用 `src/<项目名>/`
- 只放实现：测试进 `tests/`，脚本进 `scripts/`，部署文件进 `deploy/`
- 入口在哪、模块怎么分，写在本文件里——新人不读代码也该看得懂
