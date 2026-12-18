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
- **週次自動更新 ＆ リクエストベース更新（Seats.aero Pro API）**：
  - 毎週月曜 00:00 JST に GitHub Actions が自動起動し、わずか **約25〜40コール**（Pro会員上限 1,000コール/日の4%未満）で日本発着＆世界主要F/J路線を更新。
  - 必要な時だけ GitHub Actions の **Run workflow** から出発空港・到着空港・クラスを指定してオンデマンド更新も可能！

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

### 2. GitHub Secrets に 2 つ登録
リポジトリの **Settings → Secrets and variables → Actions → New repository secret** で以下を追加します：

| Secret 名 | 内容 | 取得方法 |
|---|---|---|
| `SITE_PASSWORD` | サイト閲覧用のパスコード（推測されにくい12文字以上推奨） | 任意の強力なパスフレーズ |
| `SEATS_AERO_API_KEY` | Seats.aero Pro API キー（`pro_...`） | [seats.aero](https://seats.aero/) ログイン → Settings → API |

> **セキュリティ補足**：`SITE_PASSWORD` で暗号化された `vault.enc.json` のみが公開 Pages に配置されます。十分に長いパスフレーズ（例：英数字記号12文字以上）を設定することでオフライン総当たり耐性を高く保てます。さらにサーバー側認証（Googleログイン等）が必要な場合は、同じ `dist/` を **Cloudflare Pages + Cloudflare Access（50名まで無料）** にデプロイする構成も選べます。

### 3. GitHub Pages を有効化
リポジトリの **Settings → Pages → Build and deployment → Source** を **GitHub Actions** に変更します。

### 4. 初回デプロイ実行（または毎週自動更新）
- リポジトリの **Actions → Weekly & On-Demand Award Sync + Encrypted Pages Deploy → Run workflow** をクリック。
- **即座にベースライン（43万件分析）を公開したい場合**：`mode = rebuild_only` を選んで実行すると、同梱の暗号化済 `data/baseline_vault.enc.json` を使って約30秒で公開されます（`SEATS_AERO_API_KEY` 設定前でも即公開可能）。
- **最新データへ更新したい場合**：`SEATS_AERO_API_KEY` と `SITE_PASSWORD` を登録後、`mode = weekly`（日本発着＋主要路線20束を自動取得）または `mode = custom`（指定路線だけリクエスト取得）を実行すると、約1分で暗号化ビルド＆公開が完了します。以降は毎週月曜 00:00 JST に自動更新されます。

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
