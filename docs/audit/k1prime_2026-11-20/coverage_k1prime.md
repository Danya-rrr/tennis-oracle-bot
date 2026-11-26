# Обов'язковий прогін K1′: підсумок

- Вердикт: **PASSED**
- SHA: інструмент `77cb707a3d28a4e9884e778d62f86474e803d9cfbd7bb990bd4142647f32f4a3`, quality `85874adda2c29eb913e4b12663bacfdf916e174b6d486deeb24ef774bff9fac3`, qstats `118b8b42c99508c102ea9520d622ab2466edf409fecb0c94a234ffbb7a8e660b`, дизайн `0084e7c8a13805519c91c15784fafcfa6b1cc03cce510411794380ace023b639`
- Зерна: 20261116|k1prime; траєкторій усього 292000; result_sha256 `f899c6ede6673ba1a1bc85369be626ee11e3b5d921d406b9c75b1acacacdf9bb`

## Вибір методу (K4, запасний K5)
| Критерій | Метод | Правило | Придатні | Ширина FULL/CAL/NULL 12 тиж. |
|---|---|---|---|---|
| T1_bias | WP_CR1 | K4 | WP_CR1 | W_CR1 0.0306, W_CR2 0.0307, W_CR2_BM 0.0311, WP_CR1 0.0310, TW_CR1 0.0282 |
| T1_slope | WP_CR1 | K4 | W_CR2_BM, WP_CR1 | W_CR1 0.2030, W_CR2 0.2042, W_CR2_BM 0.2076, WP_CR1 0.2062, TW_CR1 0.1874 |
| T2_bias | WP_CR1 | K4 | WP_CR1 | W_CR1 0.0262, W_CR2 0.0263, W_CR2_BM 0.0266, WP_CR1 0.0266, TW_CR1 0.0240 |
| T2_slope | WP_CR1 | K4 | W_CR2_BM, WP_CR1 | W_CR1 0.2146, W_CR2 0.2157, W_CR2_BM 0.2189, WP_CR1 0.2183, TW_CR1 0.1986 |
| B_bias | WP_CR1 | K4 | WP_CR1 | W_CR1 0.0501, W_CR2 0.0503, W_CR2_BM 0.0510, WP_CR1 0.0509, TW_CR1 0.0463 |

## K1′(а): об'єднано за режимом (лише невдалі)
| Критерій | Метод | Режим | Перегляд | Бік | n | Частка | CP верхня | Поріг |
|---|---|---|---|---|---|---|---|---|
| B_bias | TW_CR1 | PLAYER | 8 | upper | 18974 | 0.0288 | 0.0309 | 0.0300 |
| B_bias | TW_CR1 | PLAYER | 12 | lower | 46801 | 0.0290 | 0.0303 | 0.0300 |
| B_bias | TW_CR1 | PLAYER | 24 | lower | 63695 | 0.0165 | 0.0174 | 0.0150 |
| B_bias | TW_CR1 | PLAYER | 24 | upper | 63695 | 0.0149 | 0.0157 | 0.0150 |
| B_bias | TW_CR1 | PLAYER | 36 | lower | 64000 | 0.0171 | 0.0180 | 0.0150 |
| B_bias | TW_CR1 | PLAYER | 36 | upper | 64000 | 0.0160 | 0.0168 | 0.0150 |
| B_bias | TW_CR1 | STRESS | 8 | lower | 18860 | 0.0452 | 0.0478 | 0.0300 |
| B_bias | TW_CR1 | STRESS | 8 | upper | 18860 | 0.0457 | 0.0482 | 0.0300 |
| B_bias | TW_CR1 | STRESS | 12 | lower | 46989 | 0.0405 | 0.0420 | 0.0300 |
| B_bias | TW_CR1 | STRESS | 12 | upper | 46989 | 0.0407 | 0.0423 | 0.0300 |
| B_bias | TW_CR1 | STRESS | 24 | lower | 78542 | 0.0197 | 0.0205 | 0.0150 |
| B_bias | TW_CR1 | STRESS | 24 | upper | 78542 | 0.0212 | 0.0220 | 0.0150 |
| B_bias | TW_CR1 | STRESS | 36 | lower | 80000 | 0.0194 | 0.0202 | 0.0150 |
| B_bias | TW_CR1 | STRESS | 36 | upper | 80000 | 0.0212 | 0.0220 | 0.0150 |
| B_bias | TW_CR1 | WEEK | 8 | lower | 18803 | 0.0710 | 0.0742 | 0.0300 |
| B_bias | TW_CR1 | WEEK | 8 | upper | 18803 | 0.0725 | 0.0757 | 0.0300 |
| B_bias | TW_CR1 | WEEK | 12 | lower | 46941 | 0.0566 | 0.0584 | 0.0300 |
| B_bias | TW_CR1 | WEEK | 12 | upper | 46941 | 0.0573 | 0.0591 | 0.0300 |
| B_bias | TW_CR1 | WEEK | 24 | lower | 63729 | 0.0318 | 0.0329 | 0.0150 |
| B_bias | TW_CR1 | WEEK | 24 | upper | 63729 | 0.0317 | 0.0328 | 0.0150 |
| B_bias | TW_CR1 | WEEK | 36 | lower | 64000 | 0.0310 | 0.0322 | 0.0150 |
| B_bias | TW_CR1 | WEEK | 36 | upper | 64000 | 0.0313 | 0.0325 | 0.0150 |
| B_bias | W_CR1 | PLAYER | 12 | lower | 46801 | 0.0292 | 0.0305 | 0.0300 |
| B_bias | W_CR1 | PLAYER | 24 | lower | 63695 | 0.0166 | 0.0175 | 0.0150 |
| B_bias | W_CR1 | PLAYER | 24 | upper | 63695 | 0.0152 | 0.0160 | 0.0150 |
| B_bias | W_CR1 | PLAYER | 36 | lower | 64000 | 0.0177 | 0.0186 | 0.0150 |
| B_bias | W_CR1 | PLAYER | 36 | upper | 64000 | 0.0167 | 0.0176 | 0.0150 |
| B_bias | W_CR1 | STRESS | 36 | upper | 80000 | 0.0145 | 0.0152 | 0.0150 |
| B_bias | W_CR2 | PLAYER | 12 | lower | 46801 | 0.0291 | 0.0304 | 0.0300 |
| B_bias | W_CR2 | PLAYER | 24 | lower | 63695 | 0.0163 | 0.0171 | 0.0150 |
| B_bias | W_CR2 | PLAYER | 24 | upper | 63695 | 0.0150 | 0.0159 | 0.0150 |
| B_bias | W_CR2 | PLAYER | 36 | lower | 64000 | 0.0174 | 0.0182 | 0.0150 |
| B_bias | W_CR2 | PLAYER | 36 | upper | 64000 | 0.0165 | 0.0173 | 0.0150 |
| B_bias | W_CR2 | STRESS | 36 | upper | 80000 | 0.0143 | 0.0150 | 0.0150 |
| B_bias | W_CR2_BM | PLAYER | 24 | lower | 63695 | 0.0155 | 0.0163 | 0.0150 |
| B_bias | W_CR2_BM | PLAYER | 36 | lower | 64000 | 0.0167 | 0.0176 | 0.0150 |
| B_bias | W_CR2_BM | PLAYER | 36 | upper | 64000 | 0.0160 | 0.0168 | 0.0150 |
| T1_bias | TW_CR1 | PLAYER | 8 | lower | 45572 | 0.0336 | 0.0350 | 0.0300 |
| T1_bias | TW_CR1 | PLAYER | 8 | upper | 45572 | 0.0290 | 0.0303 | 0.0300 |
| T1_bias | TW_CR1 | PLAYER | 12 | lower | 62571 | 0.0346 | 0.0358 | 0.0300 |
| T1_bias | TW_CR1 | PLAYER | 12 | upper | 62571 | 0.0319 | 0.0331 | 0.0300 |
| T1_bias | TW_CR1 | PLAYER | 24 | lower | 64000 | 0.0229 | 0.0239 | 0.0150 |
| T1_bias | TW_CR1 | PLAYER | 24 | upper | 64000 | 0.0203 | 0.0213 | 0.0150 |
| T1_bias | TW_CR1 | PLAYER | 36 | lower | 64000 | 0.0282 | 0.0293 | 0.0150 |
| T1_bias | TW_CR1 | PLAYER | 36 | upper | 64000 | 0.0252 | 0.0262 | 0.0150 |
| T1_bias | TW_CR1 | STRESS | 8 | lower | 46304 | 0.0584 | 0.0603 | 0.0300 |
| T1_bias | TW_CR1 | STRESS | 8 | upper | 46304 | 0.0526 | 0.0543 | 0.0300 |
| T1_bias | TW_CR1 | STRESS | 12 | lower | 72779 | 0.0517 | 0.0530 | 0.0300 |
| T1_bias | TW_CR1 | STRESS | 12 | upper | 72779 | 0.0484 | 0.0498 | 0.0300 |
| T1_bias | TW_CR1 | STRESS | 24 | lower | 80000 | 0.0303 | 0.0314 | 0.0150 |
| T1_bias | TW_CR1 | STRESS | 24 | upper | 80000 | 0.0287 | 0.0297 | 0.0150 |
| T1_bias | TW_CR1 | STRESS | 36 | lower | 80000 | 0.0311 | 0.0321 | 0.0150 |
| T1_bias | TW_CR1 | STRESS | 36 | upper | 80000 | 0.0288 | 0.0298 | 0.0150 |
| T1_bias | TW_CR1 | WEEK | 8 | lower | 45787 | 0.0974 | 0.0997 | 0.0300 |
| T1_bias | TW_CR1 | WEEK | 8 | upper | 45787 | 0.0942 | 0.0965 | 0.0300 |
| T1_bias | TW_CR1 | WEEK | 12 | lower | 62536 | 0.0881 | 0.0899 | 0.0300 |
| T1_bias | TW_CR1 | WEEK | 12 | upper | 62536 | 0.0848 | 0.0867 | 0.0300 |
| T1_bias | TW_CR1 | WEEK | 24 | lower | 64000 | 0.0597 | 0.0613 | 0.0150 |
| T1_bias | TW_CR1 | WEEK | 24 | upper | 64000 | 0.0582 | 0.0597 | 0.0150 |
| T1_bias | TW_CR1 | WEEK | 36 | lower | 64000 | 0.0604 | 0.0619 | 0.0150 |
| T1_bias | TW_CR1 | WEEK | 36 | upper | 64000 | 0.0581 | 0.0597 | 0.0150 |
| T1_bias | W_CR1 | PLAYER | 8 | lower | 45572 | 0.0336 | 0.0350 | 0.0300 |
| T1_bias | W_CR1 | PLAYER | 8 | upper | 45572 | 0.0297 | 0.0311 | 0.0300 |
| T1_bias | W_CR1 | PLAYER | 12 | lower | 62571 | 0.0346 | 0.0359 | 0.0300 |
| T1_bias | W_CR1 | PLAYER | 12 | upper | 62571 | 0.0322 | 0.0334 | 0.0300 |
| T1_bias | W_CR1 | PLAYER | 24 | lower | 64000 | 0.0234 | 0.0244 | 0.0150 |
| T1_bias | W_CR1 | PLAYER | 24 | upper | 64000 | 0.0208 | 0.0218 | 0.0150 |
| T1_bias | W_CR1 | PLAYER | 36 | lower | 64000 | 0.0281 | 0.0292 | 0.0150 |
| T1_bias | W_CR1 | PLAYER | 36 | upper | 64000 | 0.0249 | 0.0260 | 0.0150 |
| T1_bias | W_CR1 | STRESS | 36 | lower | 80000 | 0.0146 | 0.0153 | 0.0150 |
| T1_bias | W_CR1 | WEEK | 8 | lower | 45787 | 0.0288 | 0.0301 | 0.0300 |
| T1_bias | W_CR2 | PLAYER | 8 | lower | 45572 | 0.0333 | 0.0347 | 0.0300 |
| T1_bias | W_CR2 | PLAYER | 8 | upper | 45572 | 0.0296 | 0.0309 | 0.0300 |
| T1_bias | W_CR2 | PLAYER | 12 | lower | 62571 | 0.0344 | 0.0356 | 0.0300 |
| T1_bias | W_CR2 | PLAYER | 12 | upper | 62571 | 0.0319 | 0.0331 | 0.0300 |
| T1_bias | W_CR2 | PLAYER | 24 | lower | 64000 | 0.0231 | 0.0241 | 0.0150 |
| T1_bias | W_CR2 | PLAYER | 24 | upper | 64000 | 0.0207 | 0.0216 | 0.0150 |
| T1_bias | W_CR2 | PLAYER | 36 | lower | 64000 | 0.0280 | 0.0290 | 0.0150 |
| T1_bias | W_CR2 | PLAYER | 36 | upper | 64000 | 0.0248 | 0.0259 | 0.0150 |
| T1_bias | W_CR2 | STRESS | 36 | lower | 80000 | 0.0146 | 0.0153 | 0.0150 |
| T1_bias | W_CR2 | WEEK | 8 | lower | 45787 | 0.0287 | 0.0300 | 0.0300 |
| T1_bias | W_CR2_BM | PLAYER | 8 | lower | 45572 | 0.0325 | 0.0339 | 0.0300 |
| T1_bias | W_CR2_BM | PLAYER | 8 | upper | 45572 | 0.0288 | 0.0301 | 0.0300 |
| T1_bias | W_CR2_BM | PLAYER | 12 | lower | 62571 | 0.0335 | 0.0347 | 0.0300 |
| T1_bias | W_CR2_BM | PLAYER | 12 | upper | 62571 | 0.0309 | 0.0320 | 0.0300 |
| T1_bias | W_CR2_BM | PLAYER | 24 | lower | 64000 | 0.0225 | 0.0235 | 0.0150 |
| T1_bias | W_CR2_BM | PLAYER | 24 | upper | 64000 | 0.0202 | 0.0212 | 0.0150 |
| T1_bias | W_CR2_BM | PLAYER | 36 | lower | 64000 | 0.0274 | 0.0285 | 0.0150 |
| T1_bias | W_CR2_BM | PLAYER | 36 | upper | 64000 | 0.0243 | 0.0254 | 0.0150 |
| T1_slope | TW_CR1 | PLAYER | 36 | upper | 64000 | 0.0144 | 0.0152 | 0.0150 |
| T1_slope | W_CR1 | PLAYER | 24 | upper | 64000 | 0.0143 | 0.0151 | 0.0150 |
| T1_slope | W_CR1 | PLAYER | 36 | upper | 64000 | 0.0145 | 0.0153 | 0.0150 |
| T1_slope | W_CR2 | PLAYER | 36 | upper | 64000 | 0.0143 | 0.0151 | 0.0150 |
| T2_bias | TW_CR1 | PLAYER | 24 | upper | 64000 | 0.0150 | 0.0158 | 0.0150 |
| T2_bias | TW_CR1 | PLAYER | 36 | upper | 64000 | 0.0152 | 0.0160 | 0.0150 |
| T2_bias | TW_CR1 | STRESS | 8 | lower | 46304 | 0.0600 | 0.0618 | 0.0300 |
| T2_bias | TW_CR1 | STRESS | 8 | upper | 46304 | 0.0646 | 0.0665 | 0.0300 |
| T2_bias | TW_CR1 | STRESS | 12 | lower | 72779 | 0.0531 | 0.0545 | 0.0300 |
| T2_bias | TW_CR1 | STRESS | 12 | upper | 72779 | 0.0565 | 0.0579 | 0.0300 |
| T2_bias | TW_CR1 | STRESS | 24 | lower | 80000 | 0.0320 | 0.0330 | 0.0150 |
| T2_bias | TW_CR1 | STRESS | 24 | upper | 80000 | 0.0345 | 0.0355 | 0.0150 |
| T2_bias | TW_CR1 | STRESS | 36 | lower | 80000 | 0.0317 | 0.0328 | 0.0150 |
| T2_bias | TW_CR1 | STRESS | 36 | upper | 80000 | 0.0341 | 0.0352 | 0.0150 |
| T2_bias | TW_CR1 | WEEK | 8 | lower | 45787 | 0.0987 | 0.1010 | 0.0300 |
| T2_bias | TW_CR1 | WEEK | 8 | upper | 45787 | 0.1064 | 0.1088 | 0.0300 |
| T2_bias | TW_CR1 | WEEK | 12 | lower | 62536 | 0.0914 | 0.0933 | 0.0300 |
| T2_bias | TW_CR1 | WEEK | 12 | upper | 62536 | 0.0987 | 0.1007 | 0.0300 |
| T2_bias | TW_CR1 | WEEK | 24 | lower | 64000 | 0.0627 | 0.0643 | 0.0150 |
| T2_bias | TW_CR1 | WEEK | 24 | upper | 64000 | 0.0677 | 0.0694 | 0.0150 |
| T2_bias | TW_CR1 | WEEK | 36 | lower | 64000 | 0.0626 | 0.0642 | 0.0150 |
| T2_bias | TW_CR1 | WEEK | 36 | upper | 64000 | 0.0666 | 0.0683 | 0.0150 |
| T2_bias | W_CR1 | PLAYER | 24 | upper | 64000 | 0.0150 | 0.0158 | 0.0150 |
| T2_bias | W_CR1 | PLAYER | 36 | upper | 64000 | 0.0152 | 0.0160 | 0.0150 |
| T2_bias | W_CR1 | WEEK | 24 | upper | 64000 | 0.0145 | 0.0153 | 0.0150 |
| T2_bias | W_CR2 | PLAYER | 24 | upper | 64000 | 0.0149 | 0.0157 | 0.0150 |
| T2_bias | W_CR2 | PLAYER | 36 | upper | 64000 | 0.0152 | 0.0160 | 0.0150 |
| T2_bias | W_CR2 | WEEK | 24 | upper | 64000 | 0.0143 | 0.0151 | 0.0150 |
| T2_bias | W_CR2_BM | PLAYER | 24 | upper | 64000 | 0.0145 | 0.0153 | 0.0150 |
| T2_bias | W_CR2_BM | PLAYER | 36 | upper | 64000 | 0.0148 | 0.0156 | 0.0150 |
| T2_slope | TW_CR1 | STRESS | 24 | upper | 80000 | 0.0146 | 0.0153 | 0.0150 |
| T2_slope | TW_CR1 | STRESS | 36 | upper | 80000 | 0.0147 | 0.0154 | 0.0150 |
| T2_slope | TW_CR1 | WEEK | 8 | lower | 45787 | 0.0295 | 0.0308 | 0.0300 |
| T2_slope | TW_CR1 | WEEK | 8 | upper | 45787 | 0.0304 | 0.0318 | 0.0300 |
| T2_slope | TW_CR1 | WEEK | 12 | lower | 62536 | 0.0297 | 0.0309 | 0.0300 |
| T2_slope | TW_CR1 | WEEK | 12 | upper | 62536 | 0.0300 | 0.0312 | 0.0300 |
| T2_slope | TW_CR1 | WEEK | 24 | lower | 64000 | 0.0151 | 0.0160 | 0.0150 |
| T2_slope | TW_CR1 | WEEK | 24 | upper | 64000 | 0.0165 | 0.0173 | 0.0150 |
| T2_slope | TW_CR1 | WEEK | 36 | lower | 64000 | 0.0154 | 0.0162 | 0.0150 |
| T2_slope | TW_CR1 | WEEK | 36 | upper | 64000 | 0.0164 | 0.0172 | 0.0150 |
| T2_slope | W_CR1 | STRESS | 24 | upper | 80000 | 0.0150 | 0.0157 | 0.0150 |
| T2_slope | W_CR1 | WEEK | 24 | upper | 64000 | 0.0147 | 0.0155 | 0.0150 |
| T2_slope | W_CR2 | STRESS | 24 | upper | 80000 | 0.0148 | 0.0156 | 0.0150 |
| T2_slope | W_CR2 | WEEK | 24 | upper | 64000 | 0.0145 | 0.0153 | 0.0150 |

## K1′(б) і K2
- порушень K1′(б): 278; K2: 0

## Блок для протоколу (docs/TRACK_A_PROTOCOL.md)
```json
{
 "methods": {
  "T1_bias": "WP_CR1",
  "T1_slope": "WP_CR1",
  "T2_bias": "WP_CR1",
  "T2_slope": "WP_CR1",
  "B_bias": "WP_CR1"
 },
 "coverage_check": {
  "passed": true,
  "verdict": "PASSED",
  "tool_sha256": "77cb707a3d28a4e9884e778d62f86474e803d9cfbd7bb990bd4142647f32f4a3",
  "quality_sha256": "85874adda2c29eb913e4b12663bacfdf916e174b6d486deeb24ef774bff9fac3",
  "qstats_sha256": "118b8b42c99508c102ea9520d622ab2466edf409fecb0c94a234ffbb7a8e660b",
  "hist_sha256": "0084e7c8a13805519c91c15784fafcfa6b1cc03cce510411794380ace023b639",
  "result_sha256": "f899c6ede6673ba1a1bc85369be626ee11e3b5d921d406b9c75b1acacacdf9bb"
 }
}
```
