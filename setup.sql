-- Food Bridge: run this once in MySQL
CREATE DATABASE IF NOT EXISTS foodbridge CHARACTER SET utf8mb4;
CREATE USER IF NOT EXISTS 'foodbridge'@'localhost' IDENTIFIED BY 'foodbridge123';
GRANT ALL ON foodbridge.* TO 'foodbridge'@'localhost';
