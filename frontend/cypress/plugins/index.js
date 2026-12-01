const fs = require('fs');
const path = require('path');
// Ajoute le '/' final à l'API, sans le doubler s'il est déjà présent.
const apiEndpoint = (url) => url.replace(/\/?$/, '/');

module.exports = (on, config) => {
  config.env.apiEndpoint = apiEndpoint(process.env.API_ENDPOINT || 'http://localhost:8000/');

  // Define the deleteFile task
  on('task', {
    deleteFile(filePath) {
      if (fs.existsSync(filePath)) {
        fs.unlinkSync(filePath);
        return { success: true };
      }
      return { success: false };
    },
    fileExists(filePath) {
      return fs.existsSync(filePath);
    },
    getLastDownloadFileName(downloadsDirPath) {
      if (!fs.existsSync(downloadsDirPath)) {
        return null;
      }
      const filenames = fs.readdirSync(downloadsDirPath);
      return filenames[0];
    },
  });
  return config;
};
