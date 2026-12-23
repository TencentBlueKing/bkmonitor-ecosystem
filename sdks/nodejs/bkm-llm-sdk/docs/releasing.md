# 发布 @blueking/bkm-llm-sdk

npm 包名为 `@blueking/bkm-llm-sdk`，源码目录保留为 `sdks/nodejs/bkm-llm-sdk`。以下操作从该目录执行。

## 1. 配置 npm 发布权限

在 npm 包设置的 [Trusted publishing](https://docs.npmjs.com/trusted-publishers/) 中添加 GitHub Actions，允许直接执行 `npm publish`。工作流使用 GitHub 托管的运行器和 OIDC，无需配置长期 npm Token。

| 配置项 | 值 |
| --- | --- |
| Organization or user | `TencentBlueKing` |
| Repository | `bkmonitor-ecosystem` |
| Workflow filename | `bkm-llm-sdk-nodejs-release.yml` |
| Environment | 留空 |

若首次发布时尚无包设置入口，由有权限的 `@blueking` 成员先按 [npm 公开包发布指南](https://docs.npmjs.com/creating-and-publishing-scoped-public-packages/) 发布一个预发布版本，例如 `0.1.0-rc.0`，指定 `--access public --tag next`。随后配置可信发布，保留 `0.1.0` 给正式版工作流。已发布的版本号不能复用。

## 2. 核对草稿和版本

合入 `master` 后，Release Drafter 根据 Node.js SDK 目录内的改动生成 GitHub Release 草稿。首次正式发布使用包版本，之后根据 PR 标签建议下一版本。草稿不会修改仓库中的版本号。

准备发布时，确认 `package.json` 和 `package-lock.json` 记录的版本与目标版本一致。需要升级时运行 `npm version <版本号> --no-git-tag-version`，将两个文件通过 PR 合入 `master`。确认最终标签指向包含版本改动的提交。

## 3. 触发发布并验证

推送下表格式的 Git 标签会触发发布。仅保存草稿或合入 PR 不会向 npm 发包。

| 类型 | Git 标签示例 | npm 标签 |
| --- | --- | --- |
| 正式版 | `sdks/nodejs/bkm-llm-sdk/v0.1.0` | `latest` |
| 预发布版 | `sdks/nodejs/bkm-llm-sdk/v0.2.0-rc.1` | `next` |

预发布后缀支持 `alpha.N`、`beta.N` 和 `rc.N`，其中 `N` 为非负整数。工作流校验包名、版本和 Git 标签，运行 CI 后发布通过安装验证的同一份压缩包。发布权限仅授予最后的发布任务。

在 [发布工作流](https://github.com/TencentBlueKing/bkmonitor-ecosystem/actions/workflows/bkm-llm-sdk-nodejs-release.yml) 查看结果。发布成功后核对 npm 标签，并在空目录中验证安装。以下命令以正式版为例，验证预发布版时将 `latest` 换成 `next`。

```bash
npm view @blueking/bkm-llm-sdk dist-tags --registry=https://registry.npmjs.org
npm install @blueking/bkm-llm-sdk@latest --registry=https://registry.npmjs.org
node -e 'console.log(typeof require("@blueking/bkm-llm-sdk").init)'
```

最后一条命令应输出 `function`。
