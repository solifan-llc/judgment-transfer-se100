# Judgment Transfer のシステム構成

**Lenovo ThinkEdge SE100 版　｜　1.0.98-se100.54**

[日本語ガイド](README_ja.md) · [English](ARCHITECTURE.md) · [開発者向けQ&A](FAQ_ja.md) · [検証結果](VERIFICATION_ja.md)

業務の手順書と担当者の説明から、どこまで判断条件を明文化できるかを確かめます。**機内AIが根拠の候補を選び、Judgment Transfer が原文と照合します。** 責任者が承認した条件を案件に適用する段階では、ルールエンジンが次の対応を提案するか、確認のために保留します。

## 社内ネットワークでの構成

```mermaid
flowchart TB
    PC["担当者・責任者のブラウザー"]
    subgraph HOST["Lenovo ThinkEdge SE100"]
        SSH["SSH サーバー"]
        subgraph JT["Judgment Transfer"]
            WEB["Web アプリケーション　Gunicorn / Flask"]
            AI["機内推論　OpenVINO GenAI"]
            CHECK["原文照合・確認事項の作成"]
            RULE["承認済みルールの評価"]
        end
        DATA[("原本・条件の版・承認と判定の履歴")]
    end
    PC <-->|"社内 LAN / SSH トンネル"| SSH
    SSH <-->|"Unix ソケット"| WEB
    WEB -->|"資料の整理・条件案"| AI
    AI -->|"候補"| CHECK
    WEB -->|"原本と担当者の補足"| CHECK
    WEB -->|"承認済みの条件と案件情報"| RULE
    CHECK --> DATA
    RULE --> DATA
    DATA -->|"履歴・根拠の参照"| WEB
    classDef client fill:#F8F9FB,color:#2E426B,stroke:#2E426B
    classDef service fill:#F8F9FB,color:#244E95,stroke:#244E95
    classDef inference fill:#F9F8FB,color:#5D4A8A,stroke:#5D4A8A
    classDef storage fill:#FBFAF8,color:#956B24,stroke:#956B24
    class PC,SSH client
    class WEB,CHECK,RULE service
    class AI inference
    class DATA storage
```

標準構成では、Windows 端末から社内 LAN 経由で SE100 に接続します。SSH サーバーから Web アプリケーションには、機内の Unix ソケットを通じて要求を渡します。systemd はアプリケーションのネットワークを分離し、起動時にループバック以外のインターフェースがないことを確認します。

モデルと依存パッケージを事前に配置すると、資料の解析、推論、ルール判定、記録の保存を SE100 内で実行できます。端末側では利用者が原本や結果を閲覧します。[導入のご相談](README-SE100-Application-JA.md) · [操作ガイド](README-SE100-Workspace-JA.md)

## 資料から質問が生まれるまで

| 段階 | 処理と確認箇所 |
| --- | --- |
| 1．原本を読む | テキストは行、文字を抽出できる PDF はページ、画像は原画像、録画は該当時間に戻れるようにします。画像や録画の画面には OCR、録画の発話には音声認識を使います。[資料の読み取り](app/adapters/evidence.py) · [画像・録画](app/adapters/local_media.py) |
| 2．根拠の候補を選ぶ | 通常の初回整理では、OpenVINO GenAI が **Qwen2.5-7B-Instruct INT4** を CPU 上で実行します。モデルは、業務の範囲、必要な情報、手順、判断条件、例外対応、完了条件の6観点について、該当箇所の番号を返します。根拠を見つけられない観点には「該当なし」を返します。[機内推論](app/adapters/local_ov.py) |
| 3．原文を照合する | アプリケーションが原本の版、参照位置、引用を照合します。確認できない記述は判断の根拠から外します。[参照位置の解決](app/adapters/source_locations.py) · [整理結果の検証](app/requirements_review.py) |
| 4．担当者に尋ねる | アプリケーションが、手順書に明記された要件と案件資料を照らし合わせ、対応する確認ルールで不足や矛盾を検出したときに質問を組み立てます。担当者が補足した説明も、次の整理に使う資料として保存します。[質問の作成](app/review_questions.py) |

### 例　同じ宿泊費でも照合する行が変わる理由

出張経費のデモでは、2件とも宿泊料は **18,600円** で「全額精算済」です。機内AIに照会すると、モデルは宿泊精算明細から本人カード支払額と決済完了の有無を読み取ります。アプリケーションはその値を明細の指定行と案件情報の両方に照らし、元の手順を適用して、該当する行を確定します。

| 申請者 | 本人の支払いを裏付ける記載 | 元の手順による次の対応 |
| --- | --- | --- |
| 麗 登さん | 本人名義、18,600円、決済完了 | 手順書6行目に従い、本人宛ての領収書の扱いを経費担当者に確認 |
| 永 愛さん | 本人名義、支払額、決済状況の記載なし | 手順書4行目に従い、申請者に支払明細の追加を依頼 |

本人宛てでも受け付けられる条件を担当者が補足し、責任者が承認すると、麗さんの申請だけが上長承認待ちに変わります。経費精算の可否は、引き続き上長が判断します。

[明細の照合と手順書の行の特定](app/domestic_question.py) · [出張経費の判定](app/domestic_expense.py)

## 条件の承認と案件への適用

- **条件案の確認**　機内AIは情報の抽出や判断条件の案づくりにも使います。明示された項目名と値を直接読み取れる場合は、アプリケーションが原文から取得します。担当者は案と原本を照らし、責任者は対象の案と資料の版を確認して承認します。[承認処理](app/responsible_approval.py)
- **承認済み条件の実行**　ルールエンジンは、確定した案件情報と開始時点の状態を使って条件を優先順に評価します。必要な値が不明な場合や、同じ優先度で対応が競合する場合は保留します。この判定に言語モデルは使いません。[条件の実行](app/approved_execution.py) · [評価ロジック](app/core/models.py)
- **2種類の原本の照合**　すべての対象項目の一致を求める単一の承認済みルールに対応します。書類の有無、対象案件との対応、原本の有効性、項目の一致を分けて確認します。例えば、番号が一致しても、取消処理が完了していると判定した原本では回付を提案しません。[照合対象](app/original_bindings.py) · [有効性の確認](app/review_validity.py) · [照合履歴](app/original_cases.py)

## 保存と再確認

原本と判定記録を SE100 に保存します。起動時に登録済みの原本と処理済みメディアを全件照合し、稼働中は業務データの保存前や稼働状態の確認時に新規・変更分を再検証します。台帳や原本の不整合を検出すると、新たな業務の受付を止めます。[保存先の検証](app/storage/workspace_guard.py)

手順書を差し替えた場合は、新たな版で条件を再承認します。以前の判定では当時の版と原本を参照できます。保存済みの比較記録から申請額や保留理由を直接特定できる照会は、言語モデルを呼ばずに回答します。[比較](app/comparison.py) · [記録の照会](app/comparison_answer.py)
