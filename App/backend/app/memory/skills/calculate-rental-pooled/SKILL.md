---
name: calculate-rental-pooled
description: Works out rental tax for an individual landlord with several buildings, pooled into one computation. Use when a landlord asks how rental income from more than one property is taxed.
metadata:
  ura-id: ex-rental-pooled-12
  ura-domain: domestic_tax
  ura-tools: calculate_rental_tax
---

# Pooled rental tax

## Steps

1. Identify multi-building individual landlord rental scenario
2. Execute calculate_rental_tax tool on the pooled gross rent of all the buildings
3. Explain that one annual threshold applies across all pooled buildings, with the threshold and the rental tax the tool returns

## Example

I am an individual landlord with three rental buildings in Wakiso, each bringing in UGX 20,000,000 a year.

```json
{
  "landlord_type": "individual",
  "annual_gross_rent": 60000000
}
```
