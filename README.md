# ポイントとマイルで広がる世界｜特典航空券 徹底分析アルマナック ✈️

43万件超の特典航空券データ＋23万件超のアップグレード在庫を横断解析し、**2026年最新の Vポイント・アメックス（日本発行）・Marriott Bonvoy 交換ルート**と **日本発「4人家族」「友人2人」実空席ハイライト** を備えた、**完全無料・パスコード付き GitHub Pages ウェブサイト**です。

---

## 主な特徴

- **日本発「4人家族 (4席以上)」＆「友人2人 (2席以上)」実空席ハイライト**：上部のグローバル人数切替バーと連動し、4人合計・2人合計の必要マイル／アメックス／Marriott／Vポイントを一括再計算。
- **2026年最新 3大ポイント最適ルート対応**：
  - **Vポイント**：ソラシドエア 100%（羽田⇄九州 5,000pt〜 / 沖縄 9,000pt〜）、三井住友ANAカード 60%（2026年1月のみずほルート新規終了後の新定番・既存70%も併記）、WAON/JRキューポ→JAL 50%、BA/Flying Blue 直接終了（2026年3月末）を反映。
  - **アメックス MR Plus**：ANA 1:1（年4万mi上限）、海外11社 1.25:1（上限なし）、Avios 5社 1:1相互移行ハブ（BA/Qatar/Finnair/Iberia/Aer Lingus）、エミレーツ一時休止注記を反映。
  - **Marriott Bonvoy**：6万pt→2.5万mi（Unitedは6万pt→3万miの2:1優遇！）、AA/Delta/LifeMilesボーナス除外、5泊目無料ホテル連携。
- **全10章の旅行雑誌スタイル構成**：プログラムランキング、人気旅行先26選、国内・近距離スイートスポット、世界最高峰F/J大図鑑（写真付き）、全CSV価格歪み発掘、1万〜50万pt別シミュレーター、夢の26プラン、統計SVGチャート、目的別TOP20/30全14選、条件検索エクスプローラー。
- **完全無料 × パスコード保護（Zero-Backend AES-256-GCM）**：
  - 公開 GitHub リポジトリの無料 GitHub Pages でそのまま運用可能。
  - ビルド時に分析データ全体を `PBKDF2-HMAC-SHA256 (600,000回) + AES-256-GCM` で暗号化（`dist/data/vault.enc.json`）。ブラウザ内の Web Crypto API で復号されるまで中身は一切表示されません。
- **1日3回自動監視（開放スナイパー）＋ `/trips` 便詳細深掘り ＋ メール通知（完全無料）**：
  - **00:15 JST（JAL 360日前開放直後）**・**06:00 JST（全22路線束フル更新＆サイト公開）**・**09:15 JST（ANA 355日前開放直後）** の1日3回自動稼働（合計 約100〜150 APIコール/日＝Pro上限1,000の15%未満）。
  - 上位候補を `/partnerapi/trips` で自動深掘りし、**金曜17時以降発・直行便（仕事・学校終わり出発）** や **JAL A350-1000 / ANA FLYING HONU / THE Room / SQ A380 Suites / LH B747-8** 等の実機材・発着時刻を自動判定。
  - **4人家族（金曜発→日曜戻・10月ラスト2週 10/18〜10/31・土日挟み・春休み 3/20-4/5・GW・夏休み 7/25-8/31・SW・年末年始 12/20-1/5・3連休）** と **友人2人・夫婦向け希少ファースト2席以上** の新着を HTML メールで自動プッシュ通知（14日間重複スキップ機能付き）。

---

## 無料 GitHub Pages への公開手順（5分）

### 1. GitHub リポジトリを作成してプッシュ
GitHub Free プランで GitHub Pages を無料利用するため、**Public リポジトリ**を作成して本プロジェクトをプッシュします（生CSVや平文JSONは `.gitignore` で除外済）。

```bash
cd miles-world
git init
git add .
git commit -m "Initial release: The Miles Almanac"
git branch -M main
git remote add origin https://github.com/<あなたのID>/<リポジトリ名>.git
git push -u origin main
```

### 2. GitHub Secrets に登録（必須2つ ＋ メール通知用3つ）
リポジトリの **Settings → Secrets and variables → Actions → New repository secret** で以下を追加します：

| Secret 名 | 必須/任意 | 内容 | 取得方法 |
|---|---|---|---|
| `SITE_PASSWORD` | 必須 | サイト閲覧用のパスコード（推測されにくい12文字以上推奨） | 任意の強力なパスフレーズ |
| `SEATS_AERO_API_KEY` | 毎日更新に必須 | Seats.aero Pro API キー（`pro_...`） | [seats.aero](https://seats.aero/) ログイン → Settings → API |
| `ALERT_EMAIL_TO` | 通知用 | 家族アラートの受信先メールアドレス（複数時はカンマ区切り） | ご自身のメールアドレス |
| `SMTP_USER` | 通知用 | 送信元 Gmail アドレス | ご自身の Gmail アドレス |
| `SMTP_PASS` | 通知用 | Gmail アプリパスワード（16桁・スペースなし） | Googleアカウント → セキュリティ → 2段階認証 → アプリパスワード |

*(※ `SMTP_HOST` / `SMTP_PORT` は未設定時に `smtp.gmail.com` / `465` が自動適用されます。メール通知Secretsが未設定でも毎日のサイト更新はそのまま正常稼働します)*

> **セキュリティ補足**：`SITE_PASSWORD` で暗号化された `vault.enc.json` のみが公開 Pages に配置されます。十分に長いパスフレーズ（例：英数字記号12文字以上）を設定することでオフライン総当たり耐性を高く保てます。さらにサーバー側認証（Googleログイン等）が必要な場合は、同じ `dist/` を **Cloudflare Pages + Cloudflare Access（50名まで無料）** にデプロイする構成も選べます。

### 3. GitHub Pages を有効化
リポジトリの **Settings → Pages → Build and deployment → Source** を **GitHub Actions** に変更します。

### 4. 初回デプロイ実行（または1日3回自動監視）
- リポジトリの **Actions → 3x Daily Award Sync + Release Sniper + Family & Rare First Alerts → Run workflow** をクリック。
- **即座にベースライン（43万件分析）を公開したい場合**：`mode = rebuild_only` を選んで実行すると、同梱の暗号化済 `data/baseline_vault.enc.json` を使って約30秒で公開されます（`SEATS_AERO_API_KEY` 設定前でも即公開可能）。
- **最新データへ更新したい場合**：`SEATS_AERO_API_KEY` と `SITE_PASSWORD` を登録後、`mode = daily`（全22路線束＋`/trips`深掘り＆公開）または `mode = sniper`（開放直後スナイパー速報のみ）を実行します。以降は **毎日 00:15 / 06:00 / 09:15 JST** に自動稼働します。
- **メール通知の動作テスト**：`ALERT_EMAIL_TO`・`SMTP_USER`・`SMTP_PASS` を登録後、`Run workflow` で **`4人家族＆希少Fアラートメールを今すぐ強制テスト送信`** にチェックを入れて実行すると、即座にテストメールが届きます。

---

## ローカル実行・テスト方法

```bash
# 1. ベースラインCSV（または live_awards.csv）から分析JSONを生成
python3 scripts/analyze_awards.py \
  --award-csv /path/to/01_all_award_cabin_rows.csv \
  --upgrade-csv /path/to/02_all_upgrade_rows.csv \
  --files-csv /path/to/00_files.csv \
  --out data/report_data.json

# 2. パスコード付き暗号化ビルドを生成
SITE_PASSWORD="your-passcode" python3 scripts/encrypt_site.py \
  --web-dir web \
  --data data/report_data.json \
  --out dist

# 3. ローカルプレビューサーバー起動
python3 -m http.server 8765 --directory dist
# ブラウザで http://localhost:8765 を開いてパスコードを入力！
```
