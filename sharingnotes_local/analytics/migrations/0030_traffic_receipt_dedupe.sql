ALTER TABLE receipts ADD COLUMN referrer TEXT NOT NULL DEFAULT '';
ALTER TABLE receipts ADD COLUMN country TEXT NOT NULL DEFAULT '';

CREATE TRIGGER aggregate_visit_referrer AFTER INSERT ON receipts
WHEN NEW.kind='visit'
BEGIN
  INSERT INTO traffic(day,kind,label,events)
  VALUES(NEW.day,'referrer',CASE WHEN NEW.referrer='' THEN 'direct' ELSE NEW.referrer END,1)
  ON CONFLICT(day,kind,label) DO UPDATE SET events=events+1;
END;

CREATE TRIGGER aggregate_visit_country AFTER INSERT ON receipts
WHEN NEW.kind='visit' AND NEW.country<>''
BEGIN
  INSERT INTO traffic(day,kind,label,events)
  VALUES(NEW.day,'country',NEW.country,1)
  ON CONFLICT(day,kind,label) DO UPDATE SET events=events+1;
END;
