# tws_playtime — TWS 再生時間集計ツール

Android の logcat から Bluetooth A2DP の再生開始・停止・切断を拾い、
イヤホン（MAC アドレス）ごとに **最大連続再生時間** と合計再生時間を出します。
電池が切れるまで再生させたログを読ませると、最大連続再生時間が「電池持ち」の実測値になります。

## 使い方

1. スマホと PC を USB でつなぎ、ログを取りながら再生する（電池切れで切断されるまで）

   ```bash
   adb logcat -c
   adb logcat -v year -b all > bt.log
   ```

2. 集計する（Python 3.8 以降、追加インストール不要）

   ```bash
   python3 tws_playtime.py bt.log
   ```

| オプション | 用途 |
|---|---|
| `--merge-gap 秒` | 曲の切り替わりなどの短い停止を、連続再生としてつなぐ（既定 10 秒、0 でつながない） |
| `--device MAC` | 特定のイヤホンだけ集計する（MAC の一部でも可） |
| `--csv パス` | 全区間を CSV に書き出す（Excel で開ける） |
| `--year 年` | `-v year` を付けずに取ったログの年を指定する |

## 判定に使っているログ

Android の Bluetooth サービス（`A2dpStateMachine`）が出す次の行です。

- 再生開始: `... AA:BB:CC:DD:EE:FF ... NOT_PLAYING->PLAYING`
- 再生停止: `... AA:BB:CC:DD:EE:FF ... PLAYING->NOT_PLAYING`
- 切断　　: `A2dp... AA:BB:CC:DD:EE:FF ... ->DISCONNECTED`

ログの最後まで再生中だった区間は、ログ最終行の時刻で打ち切って「ログ終端で打ち切り」と表示します。

`sample_logcat.txt` で動作を試せます。

## Android アプリ版（`TwsPlaytime.apk`）

PC を使わず、スマホ単体で記録・集計するアプリです。
logcat は普通のアプリからは読めないため、アプリが Bluetooth の公式の通知
（A2DP の再生開始・停止、接続の切断）を自分で受け取って記録します。判定の考え方は上のツールと同じです。

1. `TwsPlaytime.apk` をスマホに入れる（「提供元不明のアプリ」のインストールを許可する必要があります）
2. アプリで「記録開始」を押し、「付近のデバイス」と通知の許可を与える
3. イヤホンで音楽をリピート再生し、電池が切れるまで置いておく（画面は閉じてよい）
4. アプリを開くと、イヤホンごとの最大連続再生時間・合計・区間一覧が出る。「CSVで共有」で書き出せる

- 記録を開始した時点ですでに再生中なら、その時刻を再生開始として数えます
- 記録中にアプリが強制終了され、停止操作なしで次の記録を始めた場合、終わった時刻が分からない区間は数えません
- ソースは `android/`。ビルドは `cd android && ./gradlew assembleDebug`（Android SDK が必要）
