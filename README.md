# ☀️ CES507 – K Blok Güneş Enerjisi Analizi

İstanbul Medeniyet Üniversitesi **CES507 Rüzgâr, Güneş ve Jeotermal Enerji Sistemleri** dersi kapsamında hazırlanan bireysel araştırma projesi.

**Araştırma sorusu:** Kuzey Kampüs K Blok güneşten ne kadar enerji alıyor, gölgeler bunu nasıl değiştiriyor ve bina neredeyse sıfır enerjili bina (nSEB) hedefine nasıl yaklaştırılabilir?

📄 **Final raporu:** [CES507_K_Blok_Gunes_Analizi_Final_Raporu.pdf](CES507_K_Blok_Gunes_Analizi_Final_Raporu.pdf)

---

## 📍 Çalışma alanı

| Özellik | Değer |
|---|---|
| Bina | İMÜ Kuzey Kampüs K Blok |
| Konum | 40,995997° K, 29,065936° D |
| Bölümler | Ana çatı 15 m · arka bölümler 18 m ve 21 m · ön kademeler 6 m ve 3 m |
| Cephe yönleri | Kuzeydoğu 25,6° · Güneydoğu 113,8° · Güneybatı 203,0° · Kuzeybatı 295,6° |
| Komşu yapılar | 5 bina (yükseklik 4–9 m) |

Bina ve komşu yapıların sınırları Google Earth üzerinde çizilmiş ve KML dosyaları olarak depoda yer almaktadır.

---

## 🧭 Uygulamanın kademeleri

Proje, Streamlit ile geliştirilmiş etkileşimli bir uygulamadır (`app.py`). Uygulama altı sekmeden oluşur:

| Sekme | İçerik |
|---|---|
| ☀️ 1. Kademe – Güneş Açıları | Deklinasyon, saat açısı, zenit, yükseklik, azimut ve dört cepheye geliş açıları (Duffie & Beckman bağıntıları, pvlib ile kontrol) |
| 📊 2. Kademe – Işınım Karşılaştırması | Cephelere gelen doğrudan, yayılı ve yansıyan ışınım; PVGIS 5.3 ile karşılaştırma |
| 🌳 3. Kademe – Gölge Analizi | K Blok ve komşu binaların gölgeleri; dört mevsimden örnek günler için saatlik gölge görselleri |
| 📉 3. Kademe – Detaylı Gölge ve Enerji Kaybı | Gölgeli ve gölgesiz cephe ışınımı ile pencere güneş kazancı (12 temsili gün, 2023) |
| 🏢 4. Kademe – Çatı GES Analizi | Panel seçimi, yön ve eğim analizi, itfaiye kenar boşluğu, panel yerleşimi, yıllık üretim ve gölge kaybı |
| ⚡ 5. Kademe – nSEB Analizi | Derece-gün, ısı kayıp katsayısı, PV ile karşılama, CO₂ ve geri ödeme, BEP Yönetmeliği Madde 23 değerlendirmesi, öneriler |

---

## 📊 Ana sonuçlar

| Konu | Sonuç |
|---|---|
| Gölgenin cephe ışınımına etkisi | Yıllık %1,40 azalma |
| Gölgenin pencere güneş kazancına etkisi | Yıllık %0,87 azalma |
| Çatı PV | 79 panel · 33,97 kWp · 203° yön · 35° eğim |
| Yıllık PV üretimi | 46.230 kWh (gölgesiz) → 46.135 kWh (gölgeli), kayıp %0,21 |
| İtfaiye kenar boşluğu (1,20 m) | Panel sayısı 111 → 79 (%29 azalma) |
| Kabuk yenilemesi | Isı ihtiyacı 189.265 → 159.515 kWh/yıl (%15,7 azalma) |
| CO₂ (kabuk + PV) | 33,8 → 7,1 ton/yıl (yaklaşık %79 azalma) |
| PV geri ödeme süresi | Yaklaşık 4,9 yıl |
| nSEB – yenilenebilir payı | %75,2 (şart: en az %10) |

Varsayımlar ve sınırlılıklar raporun 8. bölümünde ayrıntılı olarak verilmiştir.

---

## ▶️ Uygulamayı çalıştırma

```bash
pip install streamlit pandas pvlib shapely plotly altair requests
streamlit run app.py
```

Uygulama PVGIS 5.3 verisini internet üzerinden çektiği için çalışırken internet bağlantısı gereklidir.

---

## 📁 Dosyalar

| Dosya | Açıklama |
|---|---|
| `app.py` | Streamlit uygulaması (tüm kademeler) |
| `KBlok_Tum_Binalar_TAM.kml` | K Blok ve komşu binaların sınırları |
| `KBlok_18m_Panel_Alani.kml`, `KBlok_21m_Bakim_Alani.kml` | Arka bölüm çatı alanları |
| `01_…kml` – `10_…kml` | KML çiziminin ara adımları |
| `CES507_K_Blok_Gunes_Analizi_Final_Raporu.pdf` | Final raporu |
| `CES507_1_Asama_Raporu.pdf` | 1. aşama raporu |
| `*.pptx` | Ara sunumlar |

---

## 🛠️ Kullanılan araçlar

- **Python** ve **Streamlit**
- **pvlib** (PVGIS verisi ve kontrol), **pandas**, **Shapely** (geometri), **Plotly** ve **Altair** (grafikler), **requests** (PVGIS API)
- **Google Earth** (bina sınırları), **Visual Studio Code**
- **Claude** (yapay zekâ destekli kodlama; kullanım raporda beyan edilmiştir)

---

## 📚 Başlıca kaynaklar

- Duffie, J. A., Beckman, W. A. ve Blair, N. (2020). *Solar Engineering of Thermal Processes, Photovoltaics and Wind* (5. baskı). Wiley.
- Avrupa Komisyonu JRC. *PVGIS 5.3*. https://re.jrc.ec.europa.eu/pvg_tools/
- Holmgren, W. F., Hansen, C. W. ve Mikofski, M. A. (2018). pvlib python. *Journal of Open Source Software*, 3(29), 884.
- TS 825:2008 ve TS 825:2024 Binalarda Isı Yalıtım Kuralları.
- Binalarda Enerji Performansı Yönetmeliği, Madde 23 · Bina Yangın Yönetmeliği, Madde 68.

Tam kaynak listesi final raporunda yer almaktadır.
