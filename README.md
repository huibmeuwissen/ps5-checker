# PS5-voorraadchecker

Kijkt automatisch bij **Coolblue** (online én ophalen in de winkel) en **Alternate** of er een
nieuwe PS5 te koop is, en stuurt een **pushmelding naar je telefoon** via de gratis app *ntfy*.
Draait gratis op GitHub Actions; je laptop hoeft niet aan.

## Wanneer krijg je een melding?

- **Direct (hoge prioriteit):** een PS5 is online te bestellen bij de winkel zelf, of bij Coolblue
  op te halen in een winkel, voor maximaal **€850**. Tik op de melding om de productpagina te openen.
- **Na 20 minuten nog steeds beschikbaar:** één herinnering.
- **Prijsdaling:** zakt de prijs van een beschikbare PS5 met €50 of meer, dan krijg je een melding.
- **Weer uitverkocht:** een korte melding, zodat je niet voor niets gaat kijken.
- **Elke ochtend rond 8 uur:** een kort overzicht per winkel met de laagste prijs, zodat je weet dat de checker draait.
- **Als een winkel steeds niet lukt** (bijv. omdat hij scripts blokkeert): één waarschuwing.

**bol, MediaMarkt, Amazon en Galaxus** blokkeren scripts en worden daarom niet gecontroleerd.
Zet daarvoor de voorraadmelding aan in hun eigen app of op hun website.

## Hoe vaak?

| Wanneer | Hoe vaak |
|---|---|
| Altijd (dag en nacht) | elk half uur |

GitHub Actions is gratis voor openbare repositories.
GitHub voert geplande taken soms een paar minuten later uit dan gepland.

## Instellen

1. Installeer **ntfy** op je telefoon (App Store / Play Store, gratis).
2. Tik op **+** en abonneer je op het onderwerp: `ps5-abcoude-e85d2d1fbe`
3. Zet de bestanden in een GitHub-repository en ga naar **Actions** → schakel workflows in.
4. Test: **Actions → PS5-voorraadcheck → Run workflow**. Binnen ~1 minuut krijg je een overzicht op je telefoon.

## Aanpassen

- Maximumprijs: `MAX_PRICE` in `.github/workflows/ps5.yml`.
- Schema: de `cron`-regels in hetzelfde bestand (tijden in UTC, Nederland = UTC+1 in de winter).
- Stoppen: **Actions → PS5-voorraadcheck → ⋯ → Disable workflow** (of de repository verwijderen).

## Beperkingen

- Winkels passen hun websites soms aan; dan kan de herkenning stoppen met werken. Het dagoverzicht laat zien of elke winkel nog lukt.
- De checker koopt niets en zet niets in een winkelmand; afrekenen doe je zelf.
