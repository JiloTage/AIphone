# AIphone

日本語でAIと音声・テキストの会話ができるWebアプリです。Cloudflare Workersで画面とAPIを配信し、Modal上のIrodori-TTS v5 Small PDD2 + irodori-cpuで音声を生成します。

## 使い方

- サイドバーの「新しい会話」で会話を作成します。
- 「通話をはじめる」を押し、マイクの使用を許可します。呼び出し中に接続準備と最初の挨拶の生成を並行し、最初の音声が届いたら呼び出し音から挨拶へ切り替わります。
- テキスト入力でも会話できます。
- 「声の設定」で話し方を調整し、参照音声を登録できます。

会話履歴はブラウザーごとに保存されます。声の設定と参照音声はアプリ全体で共有されます。

## 構成

| 用途 | サービス・モデル |
| --- | --- |
| 画面・API | Cloudflare Workers |
| 会話生成 | OpenAI `gpt-6-luna`（`reasoning.effort: none`） |
| 音声認識 | OpenAI `gpt-live-transcribe`（`delay: minimal`） |
| 音声合成 | Modal CPU、[Irodori-TTS v5 Small PDD2](https://huggingface.co/dena-ai/Irodori-TTS-v5-Small-PDD-2step)（Q8_0、2ステップ固定）、irodori-cpu（INT8）、w384-48k |

通話開始時に音声合成と音声認識のWebSocketを同時に開きます。Modalは接続を受けて起動し、irodori-cpuの準備と声の設定の読み込みが済むと通話を受け付けます。AIの返答が完成したら全文をirodori-cpuへ渡し、生成された音声を順次再生します。通話中は同じ接続を使います。

通常の返答は全文を一度に推論し、復号した音声を順に送ります。モデルの上限を超えた場合は文ごとの処理を試みます。参照音声なしでは複数回の合成で声が変わるため、上限を超えるとエラーになります。冒頭は240ミリ秒分を目安にまとめ、発話が短ければ末尾まで届いた時点で送ります。ブラウザーは再生開始時に60ミリ秒の余裕を取ります。

読み上げ中の短い物音だけでは中断せず、文字起こしで最初の言葉を認識した時点で応答を止めます。空の文字起こしや認識失敗では再生を続けます。認識結果が届くまでは、利用者の声と読み上げが重なることがあります。

## セットアップ

Node.js 22以降、uv、OpenAI・Modal・Cloudflareのアカウントが必要です。以下はリポジトリのルートで実行するPowerShellの例です。

```powershell
npm ci
uv sync --locked
$env:PYTHONIOENCODING = "utf-8"
Copy-Item wrangler.jsonc wrangler.local.jsonc
Copy-Item .env.deploy.example .env.deploy
```

`wrangler.local.jsonc` の `name` にCloudflare Worker名を指定します。`.env.deploy` にはModalのアプリ名・Secret名・Volume名を設定します。既存の設定ファイルがある場合はコピーを省略してください。

### 1. Modalの設定

```powershell
uv run modal setup
uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
```

ブラウザーでModalにログインします。生成したトークンを使い、[Modalの管理画面](https://modal.com/)でSecretを作成します。

| 項目 | 値 |
| --- | --- |
| Secret名 | `.env.deploy` の `MODAL_SECRET_NAME` |
| 環境変数名 | `MODAL_API_TOKEN` |
| 値 | 生成したトークン |

このトークンはCloudflareからModalへの接続に使います。手順3でも同じ値を登録してください。

### 2. 音声APIのデプロイ

```powershell
npm run deploy:voice
```

初回は音声合成用のirodori-cpuと参照音声の変換用のspeech.cppをビルドします。両者の版と[PDD2のGGUF](https://huggingface.co/sakasegawa/Irodori-TTS-v5-Small-PDD-2step-GGUF)のハッシュは `backend/modal_app.py` に固定しています。完了時に表示される `VoiceServer.web` のURLを次の手順で使用します。

### 3. Cloudflareの設定とデプロイ

[OpenAI Platform](https://platform.openai.com/api-keys)でAPIキーを用意します。使用するプロジェクトで、`gpt-6-luna` と `gpt-live-transcribe` が利用できる必要があります。

```powershell
npx wrangler login
npx wrangler secret put OPENAI_API_KEY --config wrangler.local.jsonc
npx wrangler secret put MODAL_API_URL --config wrangler.local.jsonc
npx wrangler secret put MODAL_API_TOKEN --config wrangler.local.jsonc
npm run deploy
```

各コマンドの入力欄に、APIキー、手順2のURL、手順1のトークンをそれぞれ入力します。デプロイ完了後、表示されたURLをブラウザーで開いてください。

## 声の設定

サイドバーの「声の設定」から速度、シード、声の指示、言語、音声の長さ、末尾の無音判定を変更できます。「声を試聴する」で確認し、「設定を保存」で反映します。保存した設定は次の通話から使われます。

### 通話中の演技

通話中の返答では、AIが会話に合わせて複数の演技タグを文頭や途中に付けられます。例：`[surprised]えっ、本当？[cheerful]おめでとう！<whisper>まだ秘密だね。</whisper>`。挨拶や事実の説明などには普段の声も使えます。追加のAI呼び出しはありません。画面と会話履歴には本文を残し、演技の指定はその返答の音声にだけ使います。通話外のテキスト会話と「声を試聴する」には自動でタグを付けません。

| 話し方 | 許可するタグ |
| --- | --- |
| いたわり・お祝い・冗談 | `[gentle]`、`[cheerful]`、`[playful]` |
| 安堵・驚き・真剣な話 | `[breathy sigh]`、`[surprised]`、`[serious]` |

角括弧の6種類に加え、同じ名前や `whisper`、`soft` を開始・終了タグで囲んで範囲指定できます。例：`<gentle>無理しないでね。</gentle>`。対応する閉じタグのない範囲指定は捨てます。複数指定や途中の指定では、全体に一つの演技をかけずに保存済みの話し方を維持します。先頭の角括弧1個だけの場合は「声の指示」が初期値のときは、その返答に合う話し方の指示を併用します。独自の指示を保存している場合はその指示を維持し、タグだけを付けます。タグの効果は参照音声や台詞によって変わります。

### ステップ数と参照音声

PDD2は2ステップ固定です。試聴が終わると、合成要求の送信から最初の音声データ受信までの時間を表示します。接続準備や音声認識、返答文の作成、再生開始までの待ち時間は含みません。保存すると他の端末でも同じ設定が使われます。

参照音声は名前を付けて登録し、使用する声として選択できます。登録できる音声は1ファイル25 MB以下、0.5〜120秒、最大32件です。アップロード時に24 kHz・モノラルPCM16 WAVへ変換します。

設定と参照音声はModal Volumeに保存され、別のブラウザーや端末でも利用できます。「初期値に戻す」を押して保存すると、設定ファイルの初期値に戻ります。

参照音声の登録時に、speech.cppで合成用の特徴量を計算して同じVolumeに保存します。登録に数秒かかる場合があります。以前の録音は最初に使うときに変換します。再起動後も同じ録音とモデル・speech.cppの版なら計算結果を再利用します。変換できなかった場合は元のWAVをirodori-cpuで変換して合成を試みます。録音を削除すると保存済みの特徴量も削除します。通話中の声は接続時のままです。

### 以前のモデルから移行する場合

同じVolume名を使うと保存済みの設定と参照音声を引き継げます。モデルの変更で読み方や声が変わるため、通話前に試聴してください。

保存済みの生成ステップ数は無視され、速度や声の設定は引き継がれます。v5 Small MFで作成済みの参照音声の特徴量は再利用します。

- v5の `instructions` は話し方の指示です。上限は256トークンで、長すぎる指示は自動で切り詰めません。声質をそろえるには参照音声を選びます。
- 通話中は同じCPUを使います。コンテナーの再起動で演算方式が変わると、同じシードでも出力が変わることがあります。
- `seconds` を指定すると発話全体の長さを決めてから話す速さを適用します。複数の文を自然につなぐには空欄にします。文間の長さはモデルが決めます。

## プロンプト・モデルの変更

| 変更する内容 | ファイル | 反映するコマンド |
| --- | --- | --- |
| 会話の性格・口調・返答の長さ | `prompts/system.txt` | `npm run deploy` |
| 通話で演技を選ぶ条件 | `prompts/call.txt` | `npm run deploy` |
| 通話の演技タグと話し方の指示 | `config/delivery.json` | `npm run deploy:voice` の後に `npm run deploy` |
| 文字起こしの文脈や固有名詞 | `prompts/transcription.txt` | `npm run deploy` |
| 話し方の初期指示 | `prompts/voice.txt` | `npm run deploy:voice` |
| 会話・文字起こしモデル | `config/models.json` | `npm run deploy` |
| 音声モデル・速度・シードの初期値 | `config/voice.json` | `npm run deploy:voice` |

画面で保存した声の設定は、ファイルの初期値より優先されます。

## ローカル開発

セットアップで作成した設定に加え、`.dev.vars.example` を `.dev.vars` にコピーし、OpenAIのAPIキー、ModalのURL、内部トークンを設定します。

```powershell
npm run dev
```

`http://127.0.0.1:8787` で開けます。

テストとビルド確認：

```powershell
node scripts/verify.mjs
```

JavaScript・Pythonのテスト、Modalモジュールの読み込み、Cloudflareのdry-runビルドを実行します。

### 初音と再生の余裕を測る

デプロイ済みのAIphoneのURLか、音声APIを設定して起動した開発サーバーのURLを指定します。

```powershell
node scripts/measure-voice.mjs http://127.0.0.1:8787
```

同じ接続で挨拶を2回、短い相づちに続く返答、単文、長文、相づちに続く長文を順に合成します。2ステップ、シード42、標準速度、参照音声なしで、話し方には手元の `prompts/voice.txt` を使います。保存設定は変更しません。Modalの利用料が発生します。マイク、音声認識、会話生成は使いません。

参照音声を選んで設定を保存し、コマンドの末尾に `--saved` を付けると、通話と同じ声・速度・話し方で6文を測れます。参照音声が未選択なら参照なしで測ります。

| 出力 | 読み方 |
| --- | --- |
| `readyMs` / `connectToFirstMs` | 接続開始から準備完了までと、最初の音声データが届くまでのミリ秒数。起動時間を調べる場合は事前にModalでコンテナーが停止していることを確認します。 |
| `firstMs` / `totalMs` | 各文の送信から初音の受信までと、完了通知までのミリ秒数 |
| `seconds` / `rtfx` | 音声の秒数と、音声の秒数を通信込みの生成秒数で割った倍率。1を超えると全体では再生に追いつきます。 |
| `minMarginMs` | 初音から即時再生すると仮定したときの最小の余裕。負の値は不足するミリ秒数で、一括受信時は `null` です。実際のスピーカーの音は測りません。 |
| `sha256` | 受信したPCMのハッシュ。異なる演算方式では同じシードでも音声が変わることがあります。 |
| `inCall` | 初回の挨拶を除く5件の初音の中央値・最大値（ミリ秒）と、1秒未満（`under1000ms`）・0.5秒以内（`within500ms`）の件数。判定には丸める前の値を使います。 |

### テキスト会話だけを確認する

次のコマンドで固定の応答を返すテキスト会話用の開発サーバーを起動します。

```powershell
node tests/browser-server.mjs
```

`http://127.0.0.1:8788` で、セッションの作成・切り替え・再読み込みを確認できます。

## 運用時の注意

- 認証はありません。アクセスできる人は有料APIを利用でき、共通の声の設定や参照音声を変更・再生・削除できます。
- 通話音声と会話内容はOpenAIへ、読み上げる文章はModalへ送信されます。
- ModalにはCPUを6コア、メモリを8 GiB要求します。ホストに余裕があるときは合成中に最大20コアまで使えます。[ModalのCPU料金](https://modal.com/docs/guide/resources)は要求量と実使用量の大きい方に基づくため、合成中に使用量が増えると料金も上がる場合があります。
- irodori-cpuはCPUの命令セットに応じて処理を選びます。AVX-512 VNNI対応機では合成に12スレッド、それ以外は20スレッドを使います。参照音声の変換時はOpenMPのスレッド数を最大12に制限します。
- 待機用コンテナーは常設しません。最大1コンテナーで同時に届いた音声合成を順番に処理するため、停止後の初回や複数人の利用時には待ち時間が発生します。
- 通話中とアイドル状態になってからの停止待機時間（設定値30秒）はModalのリソース費用がかかります。OpenAIのAPI利用料も別途発生します。
- ページを閉じたり会話を切り替えたりすると通話を終了します。端末の画面ロックやネットワーク切断でも通話が中断する場合があります。

## 関連ドキュメント

- [speech.cpp / Irodori-TTS](https://github.com/JiloTage/speech.cpp/blob/realtime-irodori/docs/models/irodori-tts.md)
- [irodori-cpu HTTPサーバー](https://github.com/nyosegawa/irodori-cpu/blob/22da4d90ac8ed938b1a3719993e9879544b27e5c/docs/serve.md)（このアプリは `backend/irodori.patch` で全文優先と登録音声の読み込みに対応）
- [Modal](https://modal.com/docs)
- [Cloudflare Workers](https://developers.cloudflare.com/workers/)
