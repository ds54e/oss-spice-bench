# SKY130 decks where ngspice takes >= 10s

Page 1 · external wall time

## 1T default

|Cohort|Deck|ngspice|Zams|ngspice / Zams|
|---|---|---|---|---|
|KNOWN|embelon-opamp-pex|PASS|CRASH|—|
|KNOWN|jku-adc-bridge|QUARANTINED|QUARANTINED|—|
|KNOWN|jku-cdac-12b-pex|WRONG|PASS|—|
|UNSEEN|caravel-ring-osc|QUARANTINED|QUARANTINED|—|
|UNSEEN|openram-1k-sram|WRONG|CRASH|—|
|UNSEEN|tt09-tdc-rc-pex|WRONG|CRASH|—|

### KNOWN
- embelon-opamp-pex · ngspice PASS, Zams CRASH
- jku-adc-bridge · ngspice QUARANTINED, Zams QUARANTINED
- jku-cdac-12b-pex · ngspice WRONG, Zams PASS
Geomean n/a · N_pass/N_total 0/3

### UNSEEN
- caravel-ring-osc · ngspice QUARANTINED, Zams QUARANTINED
- openram-1k-sram · ngspice WRONG, Zams CRASH
- tt09-tdc-rc-pex · ngspice WRONG, Zams CRASH
Geomean n/a · N_pass/N_total 0/3
Cohort A/B gap n/a

## 1T global_qualified

|Cohort|Deck|ngspice|Zams|ngspice / Zams|
|---|---|---|---|---|
|KNOWN|embelon-opamp-pex|PASS|CRASH|—|
|KNOWN|jku-adc-bridge|QUARANTINED|QUARANTINED|—|
|KNOWN|jku-cdac-12b-pex|PASS|PASS|0.21×|
|UNSEEN|caravel-ring-osc|QUARANTINED|QUARANTINED|—|
|UNSEEN|openram-1k-sram|PASS|CRASH|—|
|UNSEEN|tt09-tdc-rc-pex|PASS|CRASH|—|

### KNOWN
- embelon-opamp-pex · ngspice PASS, Zams CRASH
- jku-adc-bridge · ngspice QUARANTINED, Zams QUARANTINED
Geomean 0.213× · N_pass/N_total 1/3

### UNSEEN
- caravel-ring-osc · ngspice QUARANTINED, Zams QUARANTINED
- openram-1k-sram · ngspice PASS, Zams CRASH
- tt09-tdc-rc-pex · ngspice PASS, Zams CRASH
Geomean n/a · N_pass/N_total 0/3
Cohort A/B gap n/a

## 8T default

|Cohort|Deck|ngspice|Zams|ngspice / Zams|
|---|---|---|---|---|
|KNOWN|embelon-opamp-pex|PASS|CRASH|—|
|KNOWN|jku-adc-bridge|QUARANTINED|QUARANTINED|—|
|KNOWN|jku-cdac-12b-pex|WRONG|PASS|—|
|UNSEEN|caravel-ring-osc|QUARANTINED|QUARANTINED|—|
|UNSEEN|openram-1k-sram|WRONG|CRASH|—|
|UNSEEN|tt09-tdc-rc-pex|WRONG|CRASH|—|

### KNOWN
- embelon-opamp-pex · ngspice PASS, Zams CRASH
- jku-adc-bridge · ngspice QUARANTINED, Zams QUARANTINED
- jku-cdac-12b-pex · ngspice WRONG, Zams PASS
Geomean n/a · N_pass/N_total 0/3

### UNSEEN
- caravel-ring-osc · ngspice QUARANTINED, Zams QUARANTINED
- openram-1k-sram · ngspice WRONG, Zams CRASH
- tt09-tdc-rc-pex · ngspice WRONG, Zams CRASH
Geomean n/a · N_pass/N_total 0/3
Cohort A/B gap n/a

## 8T global_qualified

|Cohort|Deck|ngspice|Zams|ngspice / Zams|
|---|---|---|---|---|
|KNOWN|embelon-opamp-pex|PASS|CRASH|—|
|KNOWN|jku-adc-bridge|QUARANTINED|QUARANTINED|—|
|KNOWN|jku-cdac-12b-pex|PASS|PASS|0.18×|
|UNSEEN|caravel-ring-osc|QUARANTINED|QUARANTINED|—|
|UNSEEN|openram-1k-sram|NOISY|CRASH|—|
|UNSEEN|tt09-tdc-rc-pex|NOISY|CRASH|—|

### KNOWN
- embelon-opamp-pex · ngspice PASS, Zams CRASH
- jku-adc-bridge · ngspice QUARANTINED, Zams QUARANTINED
Geomean 0.181× · N_pass/N_total 1/3

### UNSEEN
- caravel-ring-osc · ngspice QUARANTINED, Zams QUARANTINED
- openram-1k-sram · ngspice NOISY, Zams CRASH
- tt09-tdc-rc-pex · ngspice NOISY, Zams CRASH
Geomean n/a · N_pass/N_total 0/3
Cohort A/B gap n/a
DISPUTED 0 
ZAMS_REF_MISMATCH 3 embelon-opamp-pex, openram-1k-sram, tt09-tdc-rc-pex

## Smoke tests (unscored)

## Quarantined and unavailable references
- caravel-ring-osc INCONCLUSIVE · passive parity failed: res_generic_po
- jku-adc-bridge INCONCLUSIVE · passive parity failed: res_generic_po

## INELIGIBLE

## Page 2 · ngspice 8T solve-only admission
- jku-cdac-12b-pex 48.6375 s (medium)
- embelon-opamp-pex 24.8596 s (medium)
- openram-1k-sram 265.591 s (heavy)
- tt09-tdc-rc-pex 31.9579 s (medium)

## Appendix · ORACLE — EXCLUDES SEARCH COST
