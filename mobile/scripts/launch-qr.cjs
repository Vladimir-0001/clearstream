const QRCode = require("qrcode");
const path = require("node:path");
const url = "exps://nas.example.ts.net:21004";
QRCode.toFile(path.join(__dirname, "../assets/launch-qr.png"), url, {
  width: 768,
  margin: 4,
  errorCorrectionLevel: "M",
})
  .then(() => console.log(url))
  .catch((error) => {
    console.error(error.message);
    process.exitCode = 1;
  });
