# Aplikasi Render Video + Audio (Auto Lirik)

Menyambung video dengan audio secara otomatis:

- Pilih **1 atau banyak video** + **1 file audio** (lagu / playlist).
- Bila video lebih dari 1, urutannya **diacak** lalu diulang dalam siklus
  acak baru sampai total durasinya menutupi panjang audio, kemudian
  dipotong **tepat sepanjang audio**. Video yang sama tidak muncul dua
  kali berturut-turut.
- **Auto lirik**: vokal pada audio dideteksi otomatis (Whisper), hasilnya
  ditampilkan untuk diperiksa/diedit, lalu dibakar ke video dengan
  highlight karaoke per kata. File `.srt` lirik juga disimpan di samping
  hasil render.
- Output MP4 H.264 + AAC, pilihan resolusi 1920x1080 (default), 1280x720,
  3840x2160, 1080x1920 (vertikal), atau asli video pertama. Video dengan
  rasio berbeda di-crop tengah agar penuh layar.
- **Speed / slow motion**: 0.25x–2x (bisa ketik sendiri, cth. 0.5 = slow
  motion). Durasi klip menyesuaikan, urutan acak tetap mengisi audio.
- **Transisi di setiap sambungan video**: crossfade (default), fade
  hitam/putih, geser kiri/kanan, wipe, lingkaran membuka, larut piksel,
  atau tanpa transisi. Durasi transisi bisa diatur 0,1–2 detik.
- **Seamless loop** (bila bahan hanya 1 video): *crossfade ujung-ke-awal*
  melarutkan akhir video ke awalnya sehingga loop tidak terasa putus,
  atau *ping-pong* (maju lalu mundur). Saat seamless aktif, transisi
  sambungan tidak dipakai karena loop-nya sudah mulus.
- **Spectrum bar** (opsional, di bagian bawah layar): bar warna, bar
  putih, atau gelombang — dengan setelan **opacity** dan tinggi layar.
- **Efek salju & hujan** (opsional, bisa dua-duanya): masing-masing
  punya setelan **opacity** sendiri.
- **Gaya lirik**: ukuran font (50–160%), posisi bawah/tengah/atas,
  warna teks, dan warna highlight karaoke (klik kotak warna untuk
  memilih).
- **Judul lagu di awal video**: teks bebas, durasi tampil dan posisi
  (atas/tengah/bawah) bisa diatur, muncul dengan fade in/out. Warna
  judul mengikuti warna teks lirik. Kosongkan bila tidak perlu.
- **Watermark / logo**: file PNG transparan, posisi 4 sudut, opacity,
  dan lebar sebagai persen layar.

## Cara pakai (Windows)

1. Install **Python 3.10+** dari python.org — centang *"Add python.exe to PATH"*.
2. Install **FFmpeg** (ffmpeg.org / `winget install Gyan.FFmpeg`), pastikan
   perintah `ffmpeg` jalan di Command Prompt.
3. Klik dua kali **`install.bat`** sekali saja (menginstall faster-whisper
   untuk auto lirik).
4. Klik dua kali **`run.bat`**.
5. Tambah video → pilih audio → (opsional) **Deteksi Lirik Dulu**, edit
   liriknya bila perlu → **RENDER**.

Render tanpa lirik tetap bisa walau langkah 3 dilewati: hilangkan centang
*"Tambahkan lirik ke video"*.

## Versi .exe (tanpa install Python di PC tujuan)

File .exe Windows harus dibangun di mesin Windows. Dua cara:

1. **Di PC sendiri**: klik dua kali **`build_exe.bat`** (butuh Python +
   internet sekali). Hasilnya folder `dist\RenderVideoAudio\` berisi
   `RenderVideoAudio.exe` + FFmpeg terbundel. Folder itu bisa dipindah
   atau dizip utuh ke PC Windows lain dan langsung jalan.
2. **Di cloud (GitHub Actions)**: push folder ini ke repo GitHub, lalu
   jalankan workflow **Build RenderVideoAudio.exe** (tab Actions →
   Run workflow). Hasilnya artifact `RenderVideoAudio-windows.zip`
   berisi .exe + FFmpeg, sudah melewati smoke test render otomatis.

Catatan: .exe tidak ditandatangani (unsigned), jadi Windows SmartScreen
mungkin menampilkan peringatan pertama kali — klik *More info → Run
anyway*. Model Whisper tetap diunduh sekali saat auto lirik pertama
dipakai.

## Catatan auto lirik

- Model Whisper diunduh **sekali** saat pertama dipakai (tiny ±75 MB,
  base ±145 MB, small ±480 MB, medium ±1,5 GB), setelah itu offline.
- **small** = seimbang akurasi/kecepatan (default). Lagu berbahasa
  Indonesia / vokal ramai: coba **medium** bila PC kuat. tiny/base cepat
  tapi sering salah dengar.
- Lirik nyanyian lebih sulit dari ucapan biasa: musik keras, reverb, dan
  vokal bertumpuk menurunkan akurasi. Karena itu hasil deteksi selalu
  bisa diedit dulu sebelum render — perbaiki kata yang salah di kotak
  lirik (format SRT, jangan ubah baris waktunya).
- Audio instrumental: tidak ada lirik yang ditampilkan.
- Punya file lirik `.srt` yang sudah akurat? Tempel isinya ke kotak
  lirik, aplikasi akan memakainya apa adanya.

## Mode command-line (opsional)

```
py render_app.py --cli --videos a.mp4 b.mp4 c.mp4 --audio lagu.mp3 ^
    --output hasil.mp4 --auto-lyrics --language id --model small
```

Opsi lain: `--resolution 1280x720`, `--lyrics-file lirik.srt`,
`--fade-out`, `--seed 123` (urutan acak yang sama tiap render),
`--speed 0.5`, `--transition fade --transition-duration 0.5`,
`--seamless crossfade` / `--seamless pingpong`,
`--spectrum cqt --spectrum-opacity 0.85`,
`--snow --snow-opacity 0.9`, `--rain --rain-opacity 0.7`,
`--lyric-font-scale 1.3 --lyric-position bottom --lyric-color "#00FFFF"
--lyric-highlight "#FF00FF"`, `--title "Judul Lagu" --title-duration 6`,
`--watermark logo.png --watermark-opacity 0.8
--watermark-position top-right --watermark-size 0.12`.

## Catatan render

- Audio panjang (playlist 1–3 jam) = render lama dan butuh ruang disk
  sementara untuk normalisasi video. Biarkan aplikasi berjalan; tombol
  **Batalkan** menghentikan render.
- Suara asli video diabaikan; yang dipakai hanya file audio pilihan.
