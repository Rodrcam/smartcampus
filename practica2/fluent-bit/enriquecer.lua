-- Completa los registros que no venían en JSON (PostgreSQL, errores de nginx)
-- para que todos tengan service, level y msg.
function enriquecer(tag, timestamp, record)
    if record["service"] == nil then
        record["service"] = tag
    end
    if record["msg"] == nil and record["log"] ~= nil then
        record["msg"] = record["log"]
        record["log"] = nil
    end
    if record["level"] == nil then
        -- nginx solo escribe en su log de errores con nivel "error" (nginx.conf)
        if tag == "frontend" then
            record["level"] = "ERROR"
        else
            local text = string.upper(record["msg"] or "")
            if string.find(text, "ERROR") or string.find(text, "FATAL") or string.find(text, "PANIC") then
                record["level"] = "ERROR"
            elseif string.find(text, "WARN") then
                record["level"] = "WARN"
            else
                record["level"] = "INFO"
            end
        end
    end
    return 2, timestamp, record
end
