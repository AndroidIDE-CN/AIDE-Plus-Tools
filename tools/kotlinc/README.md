# kotlinc

上游：[JetBrains/kotlin](https://github.com/JetBrains/kotlin) 与 [google/ksp](https://github.com/google/ksp)（Apache-2.0）。

An unofficial build of the Kotlin compiler (with KSP and the usual compiler plugins) that runs on the Android runtime. It is
built in the AIDE+ repository; this repository only adds the package description and the licenses.

## 与别的工具不同的地方

官方的 kotlinc 是 JVM 程序，没有能在 Android 上跑的构建，所以不能像别的工具那样改一改官方包：
AIDE+ 仓库的构建任务 `updateKotlinc` 把官方的 Maven 产物合并、换掉 Android 没有的 JDK 类、转成 DEX，得到 `kotlinc-toolchain.zip`。
包里没有 glibc 运行库，应用在自己的进程里加载它。

`tool.json` 的 `prebuilt.known` 钉住每个版本的 `toolchain.properties` 的 SHA-256；它列着每个文件的大小与 SHA-256。
版本 `2.4.20-2` 即工具链的 `2.4.20-shared2`。

## 打包与发布

自动流程不管它（`plan`、`build`、`smoke` 都跳过或拒绝），由人发布：

```sh
python -m packager prebuilt kotlinc --archive <AIDE+ 仓库>/tools/kotlinc/kotlinc-toolchain.zip --out out
python -m packager verify out/kotlinc-2.4.20-2-android-arm64.zip     # 可选，prebuilt 已核对过一遍
GITHUB_REPOSITORY=AndroidIDE-CN/AIDE-Plus-Tools GITHUB_SHA=$(git rev-parse origin/main) \
  bash .github/scripts/publish.sh out kotlinc-2.4.20-2 stable
```

新版本先把 `known` 里的一行加上并推到 main，再发布；发布后运行一次 *Actions → release*（或等每天的定时任务），`index.json` 就有它。
