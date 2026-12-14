# kotlinc

上游：[JetBrains/kotlin](https://github.com/JetBrains/kotlin) 与 [google/ksp](https://github.com/google/ksp)（Apache-2.0）。

An unofficial build of the Kotlin compiler (with KSP and the usual compiler plugins) that runs on the Android runtime. It is
built in the AIDE+ repository; this repository only adds the package description and the licenses.

## 与别的工具不同的地方

官方的 kotlinc 是 JVM 程序，没有能在 Android 上跑的构建，所以不能像别的工具那样改一改官方包：
AIDE+ 仓库的构建任务 `updateKotlinc` 把官方的 Maven 产物合并、换掉 Android 没有的 JDK 类、转成 DEX，得到 `kotlinc-toolchain.zip`。
包里没有 glibc 运行库，应用在自己的进程里加载它。

`tool.json` 的 `prebuilt.known` 钉住每个内部构建版本的 `toolchain.properties` SHA-256；它列着每个文件的大小与 SHA-256。
`2.4.20-2` 表示工具链构建 `2.4.20-shared2`，公开版本仍是 Kotlin 上游的 `2.4.20`。

Kotlin 2.5.0 的 AIDE+ parser/profile 已准备好，但发布前必须由同一 compiler build 的 KSP2 驱动 kotlinc 与 KSP。
截至 2026-12-14，KSP 2.3.15 的 `symbol-processing-aa` 仍声明 `META-INF/compiler.version=2.4.20-dev-6138`，
所以 AIDE+ 的版本一致性检查会阻止生成错误的 2.5 包。本仓库不新增或发布伪装的 `kotlinc-2.5.0`；
已发布的 `kotlinc-2.4.20` 和 `kotlinc-2.4.20-2` Release、下载地址及 `index.json` 条目保持不变。

## 打包与发布

每天的上游检查不处理它；手动运行 *Actions → release* 可以选择 `kotlinc` 或 `all`，从现有 `kotlinc-2.4.20-2` 包中按清单还原工具链文件，再生成 `kotlinc-2.4.20` 官方 tag。发布描述保留正数兼容 `revision`，供已发布的 AIDE+ 使用。

```sh
python -m packager prebuilt kotlinc --archive kotlinc-2.4.20-2-android-arm64.zip --revision 3 --out out
python -m packager verify out/kotlinc-2.4.20-android-arm64.zip
```

同一上游版本重打时，从已有官方包还原清单文件，复用官方 tag、附件名和兼容 revision，并替换对应 Release 的同名资产；历史 `-N` Release 保留。没有历史包的新 Kotlin 版本须先在 `known` 中钉住清单，用 `prebuilt` 从 `kotlinc-toolchain.zip` 打包（没有旧版时 `--revision 1`），验证后手动首次发布三个附件。工作流可随后重建 `index.json`。
