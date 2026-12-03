| Layer | MACs | GOP | MAC % | DDR bytes (in/out/w) | OP/B | Apple M2 time (s) | Apple M2 share |
|---|---|---|---|---|---|---|---|
| L1 conv5x5 1->64 + ReLU | 0.467 G | 0.93 | 7.6 | 0.29 / 18.66 / 1.9 K | 49 | 0.0871 | 10.1 % |
| L2 conv3x3 64->32 + ReLU | 5.375 G | 10.75 | 87.0 | 18.66 / 9.33 / 18.6 K | 384 | 0.6958 | 81.0 % |
| L3 conv3x3 32->4 | 0.336 G | 0.67 | 5.4 | 9.33 / 1.17 / 1.2 K | 64 | 0.0753 | 8.8 % |
| pixel shuffle x2 | 0.000 G | 0.00 | 0.0 | 1.17 / 1.17 / 0.0 K | 0 | 0.0003 | 0.0 % |
| **Total (layer by layer)** | 6.177 G | 12.35 | 100 | 59.8 MB | 207 | 0.8586 | 100 % |

ReLU is fused into the requantize clamp of L1 and L2, so it has no separate pass or DDR traffic. CPU times are the faster of two loop orders per layer (D13), single thread, median of the runs named in each profile file.
