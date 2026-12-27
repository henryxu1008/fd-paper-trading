# V3.3 Android 原生模拟盘

[本机服务](../../README.local-paper.md) · [Android 工程](../../mobile/android) · [设备授权](./authenticator.md)

原生应用支持 Android 9 及以上，使用系统 WebView 打开本机交易界面。支持简体中文、繁体中文、英文和日文。标题栏跟随系统语言，网页可独立切换语言。需要 USB 连接和已启动的本机模拟服务。此工程仅提供 Android 调试构建，不含 iOS 原生安装包。

## 构建与连接

1. 准备 JDK 17、Gradle 8.11.1、Android SDK Platform 35、Build Tools 35.0.0 和 Android SDK Platform Tools。配置 `JAVA_HOME` 和 `ANDROID_HOME`，确保 `gradle` 与 `adb` 可用。工程使用 [Android Gradle Plugin 8.9.2](https://developer.android.com/build/releases/agp-8-9-0-release-notes)。
2. 从仓库根目录构建并执行本地单元测试。

```powershell
gradle -p mobile/android --no-daemon :app:assembleDebug :app:testDebugUnitTest
```

3. 在电脑上按[启动指南](../../README.local-paper.md)运行合成行情实例或公开行情实例。在可信设备上启用 USB 调试、连接电脑，核对系统授权弹窗中的电脑身份。仅当已连接一台目标设备时直接运行下列命令。多台设备时在每条命令的 `adb` 后追加 `-s 设备序列号`。

```powershell
adb devices
adb install -r mobile/android/app/build/outputs/apk/debug/app-debug.apk
adb reverse tcp:38981 tcp:38981
adb reverse tcp:39081 tcp:39081
```

4. 打开 FD Paper。默认连接 `http://127.0.0.1:38981`，顶部左侧按钮在合成行情与公开行情 `39081` 间切换。两边都只进行模拟交易。可只转发要使用的端口。切换后关闭当前 WebView，并在另一实例重新登录。仅运行公开行情实例时，可从离线页面的标题栏切换。
5. 用完后移除本应用使用的转发，断开线缆，按需撤销 USB 调试授权。

```powershell
adb reverse --remove tcp:38981
adb reverse --remove tcp:39081
```

[adb reverse](https://developer.android.com/develop/ui/views/layout/webapps/access-local-server) 将手机本地端口映射到电脑同一端口。电脑服务器仍只监听回环地址。端口由同一手机上的应用共享，请仅在可信的测试设备上使用，确认转发目标后再登录。不要将服务改成监听所有网卡，也不要在手机本地启动占用相同端口的其他服务。调试 APK 使用构建环境的调试签名，不适合商店分发。

## 授权、隐私与离线行为

- **生物识别** 默认关闭。点击标题栏生物锁，通过 [AndroidX Biometric](https://developer.android.com/identity/sign-in/biometric-auth) 的强生物识别才会启用。关闭同样需要验证。开启后每次冷启动先解锁再初始化网页，进入后台立即遮挡界面，返回时需再次验证。取消验证不会解除保护。仍须正常登录并按原流程确认交易。更换设备或删除全部可用的生物特征后，应先恢复系统生物识别。必要时可清除应用数据重新登录，该操作也会删除设备上尚未核对的本地草稿，请先在电脑上核对订单。
- **通知** 默认关闭，分别记住两套模拟盘的设备授权。点击原生标题栏的通知按钮并确认。Android 13 及以上还需同意[系统通知权限](https://developer.android.com/develop/ui/compose/notifications/notification-permission)。如已禁止权限，请在系统设置允许后重新开启。再次点击可关闭并撤下通知。仅在应用前台且页面收到新消息时发出本机提醒，不使用远程推送。通知不含用户、金额、品种、价格、消息正文或跳转参数，锁屏可见性为秘密级别。五秒内重复消息仅提示一次，详情从登录后的消息中心查看。
- **网页边界** [AndroidX WebKit](https://developer.android.com/reference/androidx/webkit/WebViewCompat#addWebMessageListener(android.webkit.WebView,java.lang.String,java.util.Set,androidx.webkit.WebViewCompat.WebMessageListener)) 将单向消息入口 `fdPaperDevice` 限定在当前实例的精确来源。仅接受顶层网页的字符串 `notify`。网页不能借此启动系统授权、操作生物锁、调用下单或读取设备数据。系统 WebView 版本过旧时，请先更新 WebView。Android 网络策略只为 `127.0.0.1` 例外允许明文 HTTP。WebView 拒绝跨来源导航、文件及内容提供器访问，页面的外站链接不会在应用中打开。
- **本地状态** 不保存网页密码或恢复 WebView 页面快照，关闭系统自动备份和设备迁移备份。使用 [FLAG_SECURE](https://developer.android.com/reference/android/view/WindowManager.LayoutParams#FLAG_SECURE) 限制界面截屏和非安全显示。手机系统回收应用或重新创建页面后可能需重新登录。
- **断网** 主页面无法载入时显示目标端口和「重新连接」，修复电脑服务或重新执行转发后手动重试。重连只会打开当前实例首页，不会重新发送交易请求。已打开页面的行情断流和订单回执由网页现有状态处理。回执不确定时先检查订单中心与资金流水。
- **交易草稿** 从底栏再次进入当前交易页时保留方向、查询参数及锚点。切换方向、产品、交易对、账户或锚点会清空订单草稿及滑动预览。浏览器前进、后退采用相同规则。

## 验收

在独立、无个人数据的 Android 13 及以上模拟器上运行以下设备检查。CI 采用 API 35 模拟器。不要配置端口转发，测试会使用模拟器自己的回环端口和 [OkHttp MockWebServer](https://github.com/square/okhttp)。测试会重置应用内设备偏好并为测试应用授予系统通知权限。

```powershell
gradle -p mobile/android --no-daemon :app:connectedDebugAndroidTest
```

[本地单元测试](../../mobile/android/app/src/test/java/io/fdpaper/mobile/DevicePolicyTest.java)检查来源、锁状态与隐私通知规则。[设备测试](../../mobile/android/app/src/androidTest/java/io/fdpaper/mobile/VenueSmokeTest.java)检查锁定启动、离线、手动重连、系统已授权但应用尚未同意时的默认行为、通知内容和关闭。模拟器不覆盖实体传感器和各厂商系统策略。

请在[现场验收记录](./site-release.md)中把模拟器和真机分别填入 `acceptance.emulator` 和 `acceptance.checks.device`。真机验收请额外记录设备型号、系统版本、WebView 版本和以下各项结果。

| 检查 | 预期 |
| --- | --- |
| 先拒绝再允许系统通知 | 拒绝后不发送，授权并开启后只显示通用提醒。更换账户不泄漏上一位用户的内容 |
| 开启生物锁、切后台、取消再验证 | 后台预览看不到账户。取消后保持遮挡，验证成功才显示页面 |
| 从一个实例切换至另一个实例 | 确认后才切换，需重新登录，两套通知开关各自生效 |
| 临时拨动手势后取消 | 检查不会产生委托，只有用户完成网页确认才可能提交模拟单 |
| 拔掉线缆再接上 | 不展示可交易的过期行情，不自动重复提交交易。恢复转发后可重连并对账 |

### V6.4 现场补测

在隔离练习账户中重复点按同一次确认，核对账本只增加一次。用测试代理中断已提交模拟订单的响应，重启应用并接回 USB，核对原编号只发起查询。再用两台设备修改同一账户的类别和跨午夜静音时段，确认旧草稿提示冲突、静音期间未读仍可查、另一台设备没有自动获取权限。记录测试次数、重复入账数、未核对笔数和处置编号。仅在授权的测试设备上进行。
