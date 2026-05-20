# Soonnet 號碼布原圖下載

這是一個純靜態網頁，用相簿網址與號碼布搜尋 Soonnet 照片，然後觸發原始檔下載。

## 使用方式

開啟 `index.html`，輸入：

- Soonnet 相簿網址，例如 `https://www.soonnet.org/albumviewPhotostream?id=191528`
- 號碼布，例如 `601`

按 `搜尋` 會顯示搜尋到的照片數量，按 `下載 ZIP` 會下載原始檔並打包成一個 ZIP。

## GitHub Pages

這個資料夾可以直接放到 GitHub Pages，因為只需要靜態檔：

- `index.html`
- `soonnet_download.py` 是可選的命令列下載工具，不是網頁必要檔案。

到 GitHub repository 的 Pages 設定，選擇從 branch root 發佈即可。

## 瀏覽器注意事項

ZIP 會在瀏覽器內產生。照片很多或原始檔很大時，請等待打包完成並避免關閉頁面。
