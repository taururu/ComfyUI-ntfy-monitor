# ComfyUI-ntfy-monitor

ComfyUIで実行したすべてのプロンプトについて、ワークフローへ通知ノードを追加せずに、
次の終了状態を [ntfy](https://ntfy.sh/) へ自動通知するサーバー側の拡張です。

- ✅ 正常完了
- ❌ 実行エラー
- ⚠️ 手動中断（Interrupt）

通知処理はComfyUIのPythonプロセス側で動作するため、**ブラウザを閉じていても通知が届きます**。

## 特徴

- ワークフロー側の変更は不要（通知ノードを置く必要がない）
- GUIノードは提供しません（`NODE_CLASS_MAPPINGS = {}`）
- ComfyUI本体のファイルは一切書き換えません。`PromptServer.send_sync` を安全にラップして監視します
- 通知送信は非同期キュー＋バックグラウンドスレッドで行うため、生成処理をブロックしません
- 追加のPythonパッケージは不要です（標準ライブラリのみ）
- 設定ファイル（topic/tokenなど秘密情報）はこのリポジトリに含まれません

## インストール（手動導入）

```bash
cd <ComfyUIのフォルダ>/custom_nodes
git clone https://github.com/taururu/ComfyUI-ntfy-monitor.git
```

`config.example.json` を参考に、拡張のフォルダ直下へ設定ファイルを作成してください。

```text
<ComfyUIのフォルダ>/custom_nodes/ComfyUI-ntfy-monitor/ntfy-monitor.json
```

このファイルは`.gitignore`で除外しています。拡張のフォルダを削除すると一緒に消えるので注意してください。

作成後、**ComfyUIを完全に再起動**してください。

- ComfyUI ManagerのRestartでPythonプロセス自体が再起動される環境であれば、それで反映されます。
- 反映されない場合は、ComfyUIのプロセスを一度停止してから起動し直してください（RunPodなど）。

通知のオンオフ（`enabled`）は、通知のたびに設定ファイルを読み直して判断します。
**`enabled` を書き換えて保存するだけで、再起動なしですぐ反映されます**
（詳しくは「通知を一時的にオフにする」を参照）。それ以外の設定（`server`・`topic`など）を
変更した場合は、ComfyUIの再起動が必要です。

## 設定ファイル

次の順で読込先を決めます。

1. 環境変数 `COMFYUI_NTFY_CONFIG` で指定した絶対パス
2. 拡張のフォルダ直下の `ntfy-monitor.json`
3. `<ComfyUIのuser directory>/.secrets/ntfy-monitor.json`（RunPodのノートブックが生成する場所）

```json
{
  "enabled": true,
  "server": "https://ntfy.sh",
  "topic": "REDACTED_NTFY_TOPIC",
  "token": "",
  "priority": "high",
  "notify_success": true,
  "notify_error": true,
  "notify_interrupted": true,
  "include_prompt_id": true,
  "timeout_seconds": 10,
  "allow_http": false,
  "instance_label": "RunPod",
  "min_duration_seconds": 0
}
```

| キー | 説明 |
|---|---|
| `enabled` | `false`なら通知監視自体を無効化する |
| `server` | ntfyサーバーのURL。標準ではHTTPSのみ許可 |
| `topic` | 通知先のtopic。推測困難な長いランダム文字列を推奨 |
| `token` | 認証付きntfyを使う場合のみ設定（`Authorization: Bearer ...`） |
| `priority` | ntfyの通知優先度（`min`/`low`/`default`/`high`/`max`など） |
| `notify_success` / `notify_error` / `notify_interrupted` | イベントごとに通知するかどうか |
| `include_prompt_id` | 通知本文にPrompt IDの先頭8文字を含めるかどうか |
| `timeout_seconds` | HTTP送信のタイムアウト秒数（1〜60の範囲に丸められます） |
| `allow_http` | `true`の場合のみHTTP（非HTTPS）の`server`を許可する |
| `instance_label` | 通知タイトルの先頭に `[ラベル]` として付与する任意の名前（例: `RunPod`、`自宅PC`）。空なら付与しない。複数のComfyUIを同じtopicへ通知させる場合に、どちらからの通知か見分けるために使う |
| `min_duration_seconds` | この秒数以上かかった生成だけ通知する。`0`（既定）はすべて通知。エラーは秒数に関係なく通知する。保存すれば再起動なしで反映される |

設定ファイルが存在しない・JSONが壊れている・`enabled=false`・`topic`が空、のいずれかの場合は
通知監視を無効化し、ComfyUIは通常どおり起動します。

### 通知を一時的にオフにする（ComfyUIごとにオンオフ）

通知のオンオフは、ComfyUIごとの設定ファイルで切り替えます。
たとえば「ローカルの静止画生成は通知しない、RunPodの動画生成は通知する」場合は、
ローカル側の `ntfy-monitor.json` だけ `"enabled": false` にします。

```json
{ "enabled": false, ... }
```

- 保存した直後の次の生成から反映されます（ComfyUIの再起動は不要）。
- `"enabled": true` に戻して保存すると、また通知されます。
- RunPod側の設定ファイルは変更しないので、そちらは通知されたままです。
- オンオフが切り替わると、ComfyUIのログに `通知をオフにしました` / `通知をオンにしました` と出ます。
- 設定ファイルそのものが無い場合は、従来どおり通知監視を組み込みません。

### ワークフローごとに通知の有無を決める

ComfyUI標準のメモ（`Note` または `Markdown Note`）ノードを置き、**タイトル**を次のどちらかにします。
線をつなぐ必要はなく、指定はワークフローと一緒に保存されます。

| メモのタイトル | 動き |
|---|---|
| `ntfy:on` | `min_duration_seconds`より短くても通知する |
| `ntfy:off` | エラーも含めて通知しない |
| 指定なし | `min_duration_seconds`のルールに従う |

- 両方ある場合は`ntfy:off`を優先します。
- 設定ファイルの`enabled`や`notify_*`が`false`の場合は、`ntfy:on`でも通知しません。
- サブグラフの中に置いたメモと、ワークフロー情報を送らないAPI実行は対象外です。

### 複数のComfyUI（例: RunPod + ローカル）を同じtopicで使う場合

同じntfy topicを複数のComfyUIインスタンスで共有すると、どちらからの通知か分からなくなります。
それぞれの`ntfy-monitor.json`（またはRunPodの`settings.ini`）で`instance_label`に
`RunPod`・`自宅PC`のような別の名前を設定すると、通知タイトルの先頭に `[RunPod] ComfyUI 生成完了`
のように付与され、見分けられるようになります。

## RunPod運用での導入

このリポジトリはRunPod初期セットアップ用ノートブック（`MODEL_DL_runpod_L40S_v3x.ipynb`）から
`settings.ini` の `[custom_nodes]` 経由でcloneされ、`[ntfy]` セクションの内容から
`user/.secrets/ntfy-monitor.json` が自動生成される運用を想定しています。
`settings.ini` 自体やPodローカルの設定ファイルはこのリポジトリには含まれません。

## セキュリティについて

- `topic` / `token` / 完全な通知URL / HTTP認証ヘッダー / ntfyのレスポンス本文は、ログや例外メッセージへ出力しません。
- 通知本文にはワークフロー内容・プロンプト・入力画像名・出力画像・画像メタデータを含めません。
- エラー通知に含める例外メッセージは一行化のうえ最大300文字程度に切り詰めます（トレースバック全文は送りません）。

## 依存関係について

Python標準ライブラリ（`urllib`, `json`, `email.header` など）のみで実装しており、
`requirements.txt` に追加パッケージはありません。

## ライセンス

MIT License
