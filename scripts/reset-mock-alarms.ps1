<#
.SYNOPSIS
    清空 scada_alarms 表并重新生成 demo profile 报警数据。
.DESCRIPTION
    用于在调整 mock 报警分布后，一键重置数据库并立即查看效果。
.PARAMETER Profile
    要使用的 alarm profile，可选 demo/normal/noisy，默认 demo。
.PARAMETER DryRun
    仅打印将要执行的操作，不实际清表或生成数据。
#>
param(
    [ValidateSet("demo", "normal", "noisy")]
    [string]$Profile = "demo",

    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

# 自动加载项目根目录的 .env 文件（不覆盖已存在的环境变量）
$projectRoot = Split-Path -Parent $PSScriptRoot
$envFile = Join-Path $projectRoot ".env"
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        # 支持 KEY=VALUE，忽略注释和空行，支持带引号的值
        if ($_ -match '^\s*([^#\s][^=]*?)\s*=\s*(.*?)\s*$') {
            $key = $matches[1].Trim()
            $value = $matches[2].Trim()
            # 去掉首尾引号
            if (($value.StartsWith('"') -and $value.EndsWith('"')) -or
                ($value.StartsWith("'") -and $value.EndsWith("'"))) {
                $value = $value.Substring(1, $value.Length - 2)
            }
            if (-not [Environment]::GetEnvironmentVariable($key)) {
                [Environment]::SetEnvironmentVariable($key, $value, "Process") | Out-Null
            }
        }
    }
}

# 连接参数：环境变量 > .env > docker-compose 默认值
$dbHost = if ($env:TIMESCALEDB_HOST) { $env:TIMESCALEDB_HOST } else { "localhost" }
$dbPort = if ($env:TIMESCALEDB_PORT) { [int]$env:TIMESCALEDB_PORT } else { 5432 }
$dbName = if ($env:TIMESCALEDB_DB) { $env:TIMESCALEDB_DB } else { "manufacturing" }
$dbUser = if ($env:TIMESCALEDB_USER) { $env:TIMESCALEDB_USER } else { "postgres" }
$dbPass = if ($env:TIMESCALEDB_PASSWORD) { $env:TIMESCALEDB_PASSWORD } else { "devpassword" }

if (-not $dbPass) {
    Write-Error "TIMESCALEDB_PASSWORD 环境变量未设置，且无法从 .env 或默认值获取"
    exit 1
}

# 将实际使用的连接参数写回进程环境变量，供子进程（mock_gen.generator）继承
$env:TIMESCALEDB_HOST = $dbHost
$env:TIMESCALEDB_PORT = [string]$dbPort
$env:TIMESCALEDB_DB = $dbName
$env:TIMESCALEDB_USER = $dbUser
$env:TIMESCALEDB_PASSWORD = $dbPass

$python = if (Get-Command python -ErrorAction SilentlyContinue) { "python" } else { "python3" }

if ($DryRun) {
    Write-Host "[DryRun] 将清空 scada_alarms 并重新生成 --alarm-profile $Profile"
    exit 0
}

# data-producer 会持续增量写入报警，重置前先停止，避免污染
if (Get-Command docker -ErrorAction SilentlyContinue) {
    $producerStatus = docker ps --filter "name=data-producer-dev" --format "{{.Names}}" 2>$null
    if ($producerStatus -eq "data-producer-dev") {
        Write-Host "检测到 data-producer-dev 正在运行，先停止它..."
        docker stop data-producer-dev | Out-Null
    }
}

Write-Host "正在清空所有业务表..."
$truncateScript = @"
import psycopg2
conn = psycopg2.connect(
    host='$dbHost', port=$dbPort, dbname='$dbName', user='$dbUser', password='$dbPass'
)
cur = conn.cursor()
tables = ['scada_alarms', 'mes_workorders', 'maintenance_records', 'mes_production_records', 'quality_records', 'energy_consumption']
for tbl in tables:
    cur.execute(f'TRUNCATE TABLE {tbl} RESTART IDENTITY CASCADE;')
    print(f'{tbl} truncated')
conn.commit()
cur.close()
conn.close()
"@

& $python -c $truncateScript

Write-Host "正在重新生成 mock 报警数据（profile=$Profile）..."
& $python -m mock_gen.generator --hours 24 --alarm-profile $Profile --workorders 20 --maintenance 30 --scenarios 0 --quality-rate 0.15

Write-Host ""
Write-Host "当前 24h 报警分布："
$distributionScript = @"
import psycopg2
conn = psycopg2.connect(
    host='$dbHost', port=$dbPort, dbname='$dbName', user='$dbUser', password='$dbPass'
)
cur = conn.cursor()
cur.execute("""
    SELECT equipment_id, COUNT(*) AS cnt
    FROM scada_alarms
    WHERE time >= NOW() - INTERVAL '24 hours'
    GROUP BY equipment_id
    ORDER BY cnt DESC;
""")
rows = cur.fetchall()
if rows:
    for row in rows:
        print(f'  {row[0]}: {row[1]}')
else:
    print('  (无报警)')
cur.execute("""SELECT COUNT(*) FROM scada_alarms WHERE time >= NOW() - INTERVAL '24 hours';""")
print(f'  24h 总计: {cur.fetchone()[0]}')
cur.close()
conn.close()
"@

& $python -c $distributionScript

Write-Host ""
Write-Host "提示：data-producer-dev 已停止，如需恢复实时数据流，请运行："
Write-Host "  docker compose -p 6 -f docker-compose.dev.yml up -d data-producer"
