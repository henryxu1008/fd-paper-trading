# V8.3.3 Android 原生模拟盘

[本机服务](../../README.local-paper.md) · [Android 工程](../../mobile/android) · [设备授权](./authenticator.md)

原生应用支持 Android 9 及以上，使用系统 WebView 打开本机交易界面。支持简体中文、繁体中文、英文和日文。标题栏跟随系统语言，网页可独立切换语言。需要 USB 连接和已启动的本机模拟服务。此工程仅提供 Android 调试构建，不含 iOS 原生安装包。

## 构建与连接

1. 准备 JDK 17、Gradle 8.11.1、Android SDK Platform 35、Build Tools 35.0.0 和 Android SDK Platform Tools。配置 `JAVA_HOME` 和 `ANDROID_HOME`，确保 `gradle` 与 `adb` 可用。工程使用 [Android Gradle Plugin 8.9.2](https://developer.android.com/build/releases/agp-8-9-0-release-notes)。
2. 从仓库根目录构建并执行本地单元测试。

```powershell
gradle -p mobile/android --no-daemon :app:assembleDebug :app:testDebugUnitTest
```

3. 在电脑上按[启动指南](../../README.local-paper.md)运行合成行情实例。V8.3.3 验收仅使用合成行情。在可信设备上启用 USB 调试、连接电脑，核对系统授权弹窗中的电脑身份。仅当已连接一台目标设备时直接运行下列命令。多台设备时在每条命令的 `adb` 后追加 `-s 设备序列号`。

```powershell
adb devices
adb install -r mobile/android/app/build/outputs/apk/debug/app-debug.apk
adb reverse tcp:38981 tcp:38981
```

4. 打开 FD Paper。默认连接 `http://127.0.0.1:38981`，顶部左侧按钮在合成行情与公开行情 `39081` 间切换。切换后撤下旧提醒并关闭当前 WebView。未转发的端口会进入离线页。两套模拟盘需分别登录。上述步骤只转发合成行情端口。
5. 用完后移除本应用使用的转发，断开线缆，按需撤销 USB 调试授权。

```powershell
adb reverse --remove tcp:38981
```

如另有独立公开行情实例，原有连接方式为 `adb reverse tcp:39081 tcp:39081`，清理用 `adb reverse --remove tcp:39081`。本轮暂停交易所联调，无需运行这两条命令。

[adb reverse](https://developer.android.com/develop/ui/views/layout/webapps/access-local-server) 将手机本地端口映射到电脑同一端口。电脑服务器仍只监听回环地址。端口由同一手机上的应用共享，请仅在可信的测试设备上使用，确认转发目标后再登录。不要将服务改成监听所有网卡，也不要在手机本地启动占用相同端口的其他服务。调试 APK 使用构建环境的调试签名，不适合商店分发。

## 授权、隐私与离线行为

- **生物识别** 默认关闭。点击标题栏生物锁，通过 [AndroidX Biometric](https://developer.android.com/identity/sign-in/biometric-auth) 的强生物识别才会启用。关闭同样需要验证。开启后每次冷启动先解锁再初始化网页，进入后台立即遮挡界面，返回时需再次验证。取消验证不会解除保护。仍须正常登录并按原流程确认交易。更换设备或删除全部可用的生物特征后，应先恢复系统生物识别。必要时可清除应用数据重新登录，该操作也会删除设备上尚未核对的本地草稿，请先在电脑上核对订单。
- **通知** 默认关闭，分别记住两套模拟盘的设备授权。点击原生标题栏的通知按钮并确认。Android 13 及以上还需同意[系统通知权限](https://developer.android.com/develop/ui/compose/notifications/notification-permission)。如已禁止权限，请在系统设置允许后重新开启。再次点击可关闭并撤下通知。仅在应用前台且页面收到新消息时发出本机提醒，不使用远程推送。通知不含用户、金额、品种、价格、消息正文或跳转参数，锁屏可见性为秘密级别。五秒内重复消息仅提示一次，详情从登录后的消息中心查看。
- **网页边界** [AndroidX WebKit](https://developer.android.com/reference/androidx/webkit/WebViewCompat#addWebMessageListener(android.webkit.WebView,java.lang.String,java.util.Set,androidx.webkit.WebViewCompat.WebMessageListener)) 将两个消息入口限定在当前实例顶层网页。旧入口 `fdPaperDevice` 只接受 `notify`。新入口 `fdPaperDelivery` 只接受 `notify:` 和 32 位小写十六进制随机码，回传同一随机码和投递状态。原生端不保存随机码，网页不传账户号或消息号。网页不能借此启动系统授权、操作生物锁或下单。系统 WebView 版本过旧时，请先更新 WebView。Android 网络策略只为 `127.0.0.1` 例外允许明文 HTTP。WebView 拒绝跨来源导航、文件及内容提供器访问，页面的外站链接不会在应用中打开。
- **本地状态** 不保存网页密码或恢复 WebView 页面快照，关闭系统自动备份和设备迁移备份。使用 [FLAG_SECURE](https://developer.android.com/reference/android/view/WindowManager.LayoutParams#FLAG_SECURE) 限制界面截屏和非安全显示。手机系统回收应用或重新创建页面后可能需重新登录。
- **断网** 首次载入首页的 GET 遇到连接中断、超时或 HTTP 408、502、503、504，应用在前台等待 4 秒重试，再次失败则等待 12 秒重试一次。切后台或锁定会取消计时，返回并解锁后重新计时。其他地址、已打开页面的后续导航、POST 和权限错误均不自动重试。手动「重新连接」只打开当前实例首页。已进入交易页后，断流和订单回执由网页处理。回执不确定时先核对原单和资金流水。
- **交易草稿** 从底栏再次进入当前交易页时保留方向、查询参数及锚点。切换方向、产品、交易对、账户或锚点会清空订单草稿及滑动预览。浏览器前进、后退采用相同规则。

## 验收

在独立、无个人数据的 Android 13 及以上模拟器上运行以下设备检查。CI 采用 API 35 模拟器。不要配置端口转发，测试会使用模拟器自己的回环端口和 [OkHttp MockWebServer](https://github.com/square/okhttp)。测试会重置应用内设备偏好并为测试应用授予系统通知权限。

```powershell
gradle -p mobile/android --no-daemon :app:connectedDebugAndroidTest
```

[本地单元测试](../../mobile/android/app/src/test/java/io/fdpaper/mobile/DevicePolicyTest.java)检查来源、锁状态、重试范围、去重和通知回执。[设备测试](../../mobile/android/app/src/androidTest/java/io/fdpaper/mobile/VenueSmokeTest.java)检查锁定启动、手动重连、原生读屏属性、HTTP 503 后切后台暂停与回前台恢复、无权限与已提交两类回执、通用通知内容和关闭。模拟器不覆盖实体传感器、实际读屏语音和各厂商系统策略。

请在[现场验收记录](./site-release.md)中把模拟器和真机分别填入 `acceptance.emulator` 和 `acceptance.checks.device`。真机验收请额外记录设备型号、系统版本、WebView 版本和以下各项结果。

| 检查 | 预期 |
| --- | --- |
| 先拒绝再允许系统通知 | 拒绝后不发送，授权并开启后只显示通用提醒。更换账户不泄漏上一位用户的内容 |
| 开启生物锁、切后台、取消再验证 | 后台预览看不到账户。取消后保持遮挡，验证成功才显示页面 |
| 从一个实例切换至另一个实例 | 确认后才切换，需重新登录，两套通知开关各自生效 |
| 临时拨动手势后取消 | 检查不会产生委托，只有用户完成网页确认才可能提交模拟单 |
| 拔掉线缆再接上 | 不展示可交易的过期行情，不自动重复提交交易。恢复转发后可重连并对账 |

### V8.3.3 真机操作

使用独立练习账户。按设备分别记录日期、应用版本、测试次数、失败次数及处置结果。通知测试先在系统里开启通知栏显示，逐次比对实际通知栏，避免把网页提示计为送达。测试时不要记录账户、设备序列号、订单正文或网关凭据。

1. 在 Android 系统设置关闭 FD Paper 通知，回应用确认标题栏为「通知已关」。在「移动设置」点「发送测试通知」，应提示检查权限，系统无新提醒。在系统重新允许后，回应用再手动打开标题栏通知并补发测试通知。若应用进程被回收，先登录再测。旧账户或静音时段的历史消息不得自动补发。
2. 将网页分类设为允许并退出消息列表，触发两条练习消息。五秒内已有通用提醒时会合并，仍可在消息中心查到两条。对比系统通知与站内未读。再关闭当前通知、切后台、制造新消息并返回，只对本会话最新且仍符合条件的未读消息进行有限补送。切换账户、已读、关权限均须停止旧任务。应用被杀后需在消息中心核对未读。
3. 启用 TalkBack，将系统文字放大到 200%，按顺序检查切换行情、设备通知、生物锁、交易预览、消息中心和「原请求核对」。缩放 WebView，检查横屏窄屏下离线帮助仍可滚动至「重新连接」。断线时应能听到离线说明，聚焦重连后能继续进入网页。锁定后读屏不得再读出账户和交易内容。
4. 分别在首次安装和已在线访问新版、由 Service Worker 控制首页的设备上，断开合成行情的 USB 转发后冷启动。正常网络失败和返回成功状态码的离线提示页都应进入同一原生重连流程。后者通过页面头部的 `fd-paper-offline` 标记识别。确认启动首页只按 4 秒、12 秒自动重试 GET，期间切后台应暂停重连。重新转发并回前台，检查首页恢复。确认其他页面、订单和资产请求均未自动重发。
5. 在已登录的模拟交易页单独中断提交回执，按[弱网核对](./device.md)检查原编号、另一台设备的只读查询及原设备主动解除。记录完整恢复耗时与仍未核对的数量。另在两台获授权设备上验证通知各至多提示一次，账户已读状态同步，拒绝权限和用户静音都能抑制系统提醒。

回执 `posted` 表示应用已向系统提交通知，或已合并到通知栏内五秒内的通用提醒。它不能证明用户看见通知。`muted` 表示设备开关或系统权限阻止发送。`retry` 表示暂时无法确认，例如页面尚未就绪或短时间内前一条提醒已被清除。即使系统抑制了提醒，仍应到消息中心核对原始记录。

### V6.4 现场补测

在隔离练习账户中重复点按同一次确认，核对账本只增加一次。用测试代理中断已提交模拟订单的响应，重启应用并接回 USB，核对原编号只发起查询。再用两台设备修改同一账户的类别和跨午夜静音时段，确认旧草稿提示冲突、静音期间未读仍可查、另一台设备没有自动获取权限。记录测试次数、重复入账数、未核对笔数和处置编号。仅在授权的测试设备上进行。
