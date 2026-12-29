import { useState } from "react";

type Props = { person: { name: string; avatar: string | null }; size: number };

export function Avatar({ person, size }: Props) {
  const [failed, setFailed] = useState(false);
  const style = { width: size, height: size, fontSize: size * 0.42 };
  if (person.avatar && !failed) {
    return (
      <img
        className="avatar"
        style={style}
        src={person.avatar}
        alt=""
        loading="lazy"
        referrerPolicy="no-referrer"
        onError={() => setFailed(true)}
      />
    );
  }
  return (
    <span className="avatar blank" style={style}>
      {(person.name.trim()[0] || "?").toUpperCase()}
    </span>
  );
}
